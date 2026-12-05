"""Fetch live 7-day Open-Meteo weather signals averaged across 6 points in Occitanie."""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from typing import Any

from ..config import OCCITANIE_WEATHER_POINTS

_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def get_occitanie_weather_signals() -> dict[str, Any]:
    """Return live 6-point average Temperature (°C), Wind at 100m (m/s), Cloud cover (%), & Radiation."""
    now = time.time()
    if _CACHE["data"] and (now - _CACHE["ts"] < 600):
        return _CACHE["data"]

    lats = ",".join(str(p[1]) for p in OCCITANIE_WEATHER_POINTS)
    lons = ",".join(str(p[2]) for p in OCCITANIE_WEATHER_POINTS)
    params = urllib.parse.urlencode(
        {
            "latitude": lats,
            "longitude": lons,
            "hourly": "temperature_2m,wind_speed_100m,cloud_cover,shortwave_radiation",
            "wind_speed_unit": "ms",
            "forecast_days": 7,
            "timezone": "UTC",
        }
    )
    url = f"https://api.open-meteo.com/v1/forecast?{params}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Fenetre-Occitanie/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        items = payload if isinstance(payload, list) else [payload]

        temps, winds, clouds, rads = [], [], [], []
        for it in items:
            h = it.get("hourly", {})
            if h.get("temperature_2m"):
                temps.append(sum(h["temperature_2m"][:168]) / max(1, len(h["temperature_2m"][:168])))
            if h.get("wind_speed_100m"):
                winds.append(sum(h["wind_speed_100m"][:168]) / max(1, len(h["wind_speed_100m"][:168])))
            if h.get("cloud_cover"):
                clouds.append(sum(h["cloud_cover"][:168]) / max(1, len(h["cloud_cover"][:168])))
            if h.get("shortwave_radiation"):
                rads.append(sum(h["shortwave_radiation"][:168]) / max(1, len(h["shortwave_radiation"][:168])))

        data = {
            "source": "Open-Meteo Live · 6 points in Occitanie",
            "points": [p[0] for p in OCCITANIE_WEATHER_POINTS],
            "temp_c": round(sum(temps) / max(1, len(temps)), 1),
            "wind_100m_ms": round(sum(winds) / max(1, len(winds)), 1),
            "cloud_cover_pct": round(sum(clouds) / max(1, len(clouds)), 0),
            "solar_wm2": round(sum(rads) / max(1, len(rads)), 0),
            "live": True,
        }
    except Exception:
        data = {
            "source": "Occitanie Dec Reference · 6 points",
            "points": [p[0] for p in OCCITANIE_WEATHER_POINTS],
            "temp_c": 7.4,
            "wind_100m_ms": 7.8,
            "cloud_cover_pct": 34,
            "solar_wm2": 142,
            "live": False,
        }

    _CACHE["ts"] = now
    _CACHE["data"] = data
    return data
