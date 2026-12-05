from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import torch

from timestral import TimestralForecaster


# ============================================================
# CONFIGURATION
# ============================================================

DATA_DIR = Path("data")
OUTPUT_DIR = Path("outputs")

DATA_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

MODEL_ID = "mistralai/Timestral-209M"

# Hourly resolution: 1 step = 1 hour.
HORIZONS = {
    "1_hour": 1,
    "1_day": 24,
    "1_week": 168,
}

# Use up to 90 days of hourly context.
CONTEXT_LENGTH = 24 * 90

# Dataset fields used as joint forecast targets.
TARGET_COLUMNS = [
    "consommation",
    "thermique",
    "nucleaire",
    "eolien",
    "solaire",
    "hydraulique",
    "bioenergies",
    "pompage",
    "ech_physiques",
    "stockage_batterie",
    "destockage_batterie",
]


# ============================================================
# 1. LOAD DATA
# ============================================================

def load_raw_data():
    csv_files = list(DATA_DIR.glob("*.csv"))

    if not csv_files:
        raise FileNotFoundError("No CSV file found in the data folder.")

    if len(csv_files) > 1:
        raise ValueError(
            f"Multiple CSV files found: {csv_files}. "
            "Please specify which dataset to use."
        )

    df = pd.read_csv(csv_files[0], low_memory=False)

    df["date_heure"] = pd.to_datetime(
        df["date_heure"], utc=True, errors="coerce"
    )

    return df.sort_values("date_heure").reset_index(drop=True)


# ============================================================
# 2. CLEAN AND PREPARE DATA
# ============================================================

def prepare_data(raw: pd.DataFrame) -> pd.DataFrame:

    df = raw.copy()

    # Timestamp is supplied in UTC.
    df["date_heure"] = pd.to_datetime(
        df["date_heure"],
        utc=True,
        errors="coerce",
    )

    df = df.dropna(subset=["date_heure"])

    # Prefer definitive observations over consolidated ones
    # when both exist for the same timestamp.
    if "nature" in df.columns:
        df["nature_priority"] = (
            df["nature"]
            .astype(str)
            .str.lower()
            .str.contains("définitives|definitives")
            .astype(int)
        )

        df = df.sort_values(
            ["date_heure", "nature_priority"]
        )

        df = df.drop_duplicates(
            subset=["date_heure"],
            keep="last",
        )

    df = df.set_index("date_heure").sort_index()

    available = [
        col for col in TARGET_COLUMNS
        if col in df.columns
    ]

    if "consommation" not in available:
        raise ValueError("Missing consumption column.")

    # Convert numeric fields. Some source fields are strings.
    for col in available:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    # Remove columns that are entirely missing or constant.
    selected = []

    for col in available:
        if df[col].notna().sum() == 0:
            continue

        if df[col].nunique(dropna=True) <= 1:
            print(f"Skipping constant/empty variable: {col}")
            continue

        selected.append(col)

    df = df[selected]

    # Aggregate half-hourly measurements to hourly means.
    # UTC avoids daylight-saving irregularities.
    hourly = df.resample("1h").mean()

    # Reindexing ensures a regular hourly timeline.
    full_index = pd.date_range(
        start=hourly.index.min().floor("h"),
        end=hourly.index.max().floor("h"),
        freq="1h",
        tz="UTC",
    )

    hourly = hourly.reindex(full_index)
    hourly.index.name = "timestamp"

    # Keep missing values as NaN. Timestral supports NaN
    # observations, so we do not interpolate future information.
    hourly = hourly.astype(np.float32)

    print("\nPrepared dataset:")
    print(hourly.shape)
    print(hourly.head())
    print("\nMissing values:")
    print(hourly.isna().sum())

    return hourly


# ============================================================
# 3. SEASONAL-NAIVE BASELINE
# ============================================================

def seasonal_naive(
    history: np.ndarray,
    horizon: int,
    seasonal_period: int,
) -> np.ndarray:
    """
    history shape: (variables, time)
    output shape:  (variables, horizon)
    """

    pattern = history[:, -seasonal_period:]

    repeats = int(np.ceil(horizon / seasonal_period))

    forecast = np.tile(pattern, (1, repeats))

    return forecast[:, :horizon]


# ============================================================
# 4. METRICS
# ============================================================

def to_numpy(x) -> np.ndarray:
    """Timestral returns torch tensors; convert to numpy arrays."""
    if hasattr(x, "detach"):
        x = x.detach().cpu().numpy()
    return np.asarray(x)


def calculate_metrics(
    actual: np.ndarray,
    predicted: np.ndarray,
    columns: list[str],
    model_name: str,
    horizon_name: str,
) -> list[dict]:

    results = []

    for i, column in enumerate(columns):

        y_true = actual[i]
        y_pred = predicted[i]

        valid = (
            np.isfinite(y_true)
            & np.isfinite(y_pred)
        )

        if valid.sum() == 0:
            continue

        error = y_true[valid] - y_pred[valid]

        mae = np.mean(np.abs(error))
        rmse = np.sqrt(np.mean(error ** 2))

        denominator = np.sum(np.abs(y_true[valid]))

        wape = (
            np.sum(np.abs(error)) / denominator * 100
            if denominator > 0
            else np.nan
        )

        results.append({
            "horizon": horizon_name,
            "model": model_name,
            "variable": column,
            "MAE": mae,
            "RMSE": rmse,
            "WAPE_percent": wape,
        })

    return results


# ============================================================
# 5. LOAD TIMESTRAL
# ============================================================

def load_model():

    device = "cuda" if torch.cuda.is_available() else "cpu"

    print(f"\nLoading Timestral on {device}...")

    model = TimestralForecaster.from_pretrained(
        MODEL_ID,
        device=device,
    )

    return model


# ============================================================
# 6. MULTIVARIATE FORECAST
# ============================================================

def run_forecasts(
    model,
    data: pd.DataFrame,
):

    columns = list(data.columns)

    max_horizon = max(HORIZONS.values())

    if len(data) <= max_horizon + 100:
        raise ValueError(
            "Not enough hourly observations for the selected horizons."
        )

    # Hold out the final week for evaluation.
    origin = len(data) - max_horizon

    history_df = data.iloc[:origin]
    actual_df = data.iloc[origin:origin + max_horizon]

    context_length = min(
        CONTEXT_LENGTH,
        len(history_df),
    )

    context_df = history_df.iloc[-context_length:]

    # Timestral expects (batch, variates, time).
    context = (
        context_df
        .to_numpy(dtype=np.float32)
        .T[None, :, :]
        .copy()
    )

    print("\nForecast origin:", history_df.index[-1])
    print("Context shape:", context.shape)
    print("Variables:", columns)

    all_metrics = []
    all_forecasts = []

    for horizon_name, horizon in HORIZONS.items():

        print(f"\nForecasting {horizon_name} ({horizon} steps)...")

        # Joint multivariate forecast.
        forecast = model.forecast(
            context,
            prediction_length=horizon,
        )

        median = to_numpy(forecast.median[0])
        lower = to_numpy(forecast.quantile(0.1)[0])
        upper = to_numpy(forecast.quantile(0.9)[0])

        actual = (
            actual_df
            .iloc[:horizon]
            .to_numpy(dtype=np.float32)
            .T
        )

        # Seasonal baseline:
        # 24 hours for short horizons, 168 hours for a week.
        seasonal_period = (
            168 if horizon == 168 else 24
        )

        baseline = seasonal_naive(
            context[0],
            horizon,
            seasonal_period,
        )

        all_metrics.extend(
            calculate_metrics(
                actual,
                median,
                columns,
                "Timestral",
                horizon_name,
            )
        )

        all_metrics.extend(
            calculate_metrics(
                actual,
                baseline,
                columns,
                "Seasonal_Naive",
                horizon_name,
            )
        )

        # Store forecast values in a tidy dataframe.
        timestamps = actual_df.index[:horizon]

        for i, column in enumerate(columns):

            for step, timestamp in enumerate(timestamps):

                all_forecasts.append({
                    "timestamp": timestamp,
                    "horizon": horizon_name,
                    "variable": column,
                    "actual": actual[i, step],
                    "timestral_median": median[i, step],
                    "timestral_p10": lower[i, step],
                    "timestral_p90": upper[i, step],
                    "seasonal_naive": baseline[i, step],
                })

    return all_forecasts, all_metrics


# ============================================================
# 7. MAIN
# ============================================================

def main():

    print("Starting Occitanie energy forecasting project")

    data = load_raw_data()

    cleaned = prepare_data(data)

    model = load_model()

    forecasts, metrics = run_forecasts(
        model,
        cleaned,
    )

    forecast_df = pd.DataFrame(forecasts)
    metrics_df = pd.DataFrame(metrics)

    forecast_df.to_csv(
        OUTPUT_DIR / "forecasts.csv",
        index=False,
    )

    metrics_df.to_csv(
        OUTPUT_DIR / "evaluation_metrics.csv",
        index=False,
    )

    print("\n==============================")
    print("FORECASTING COMPLETED")
    print("==============================")

    print("\nMetrics:")
    print(
        metrics_df.groupby(
            ["horizon", "model"]
        )[["MAE", "RMSE", "WAPE_percent"]]
        .mean()
        .round(2)
    )

    print("\nFiles saved:")
    print(OUTPUT_DIR / "forecasts.csv")
    print(OUTPUT_DIR / "evaluation_metrics.csv")


if __name__ == "__main__":
    main()
