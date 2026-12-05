/**
 * FENÊTRE // Occitanie — Frontend Controller
 * Mistral Vibe Split Workspace × ClickHouse Obsidian & Electric Yellow
 * × Animated 52px White Mistral Pixel Cat on 4-Band Sunset Footer
 */

(() => {
  const VIEW_TITLES = {
    command: "Forecast & Plan",
    backtest: "Unseen Proof",
    actions: "Human Approvals",
    jobs: "Job Book & Rules",
  };

  const STARTER_PROMPTS = [
    {
      kind: "plan",
      label: "Find safest 4h window for Toulouse CCGT (100 MW)",
      desc: "Run Timestral-209M + Optimizer + Mistral Large 4 + Critic",
    },
    {
      kind: "catch",
      label: "Test the critic: injected mismatch, re-plan on loop 2",
      desc: "Injects +420 MW mismatch on Loop 1 so Critic catches & triggers re-plan",
    },
    {
      kind: "chat",
      label: "Why shouldn't we schedule by habit at Occitanie midday?",
      desc: "Ask Mistral Large 4 grounded in live Timestral q10–q90 & weather",
    },
    {
      kind: "chat",
      label: "Compare Plan P1 vs Alternative P2 against runbook R1–R10",
      desc: "Grounded trade-off check via fenetre/llm.py → Langfuse",
    },
  ];

  const state = {
    activeTab: "command",
    activeSeries: "residual_load",
    horizonH: 168,
    viewingAlt: false,
    streaming: false,
    xrayOpen: false,
    catGuideOpen: false,
    chatExpanded: false,
    status: null,
    series: null,
    origin: "",
    optimizer: null,
    recommendedPlan: null,
    alternativePlan: null,
    weather: null,
    lastRun: null,
    forecastChart: null,
    backtestChart: null,
    backtestLoaded: false,
    proposals: [],
  };

  const $ = (id) => document.getElementById(id);

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtNum(v, dec = 0) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "—";
    return n.toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec });
  }

  function fmtUsd(v) {
    const c = Number(v || 0);
    if (c === 0) return "$0.00";
    return c < 0.01 ? `$${c.toFixed(5)}` : `$${c.toFixed(4)}`;
  }

  function fmtShortDay(tsStr) {
    const d = new Date(tsStr.replace(" ", "T") + "Z");
    const wk = d.toLocaleDateString("en-US", { weekday: "short", timeZone: "UTC" });
    return `${wk} ${d.getUTCDate()}`;
  }

  function fmtFullDay(tsStr) {
    const d = new Date(tsStr.replace(" ", "T") + "Z");
    return d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
  }

  function renderMarkdown(md) {
    const safe = esc(md || "");
    const lines = safe.split("\n");
    let html = "";
    let inList = false;
    const inlineFmt = (s) =>
      s
        .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
        .replace(/`([^`]+)`/g, "<code>$1</code>")
        .replace(/\*(.+?)\*/g, "<em>$1</em>");

    for (const raw of lines) {
      const line = raw.trim();
      if (!line) {
        if (inList) { html += "</ul>"; inList = false; }
        continue;
      }
      if (/^#{1,4}\s+/.test(line)) {
        if (inList) { html += "</ul>"; inList = false; }
        html += `<h4>${inlineFmt(line.replace(/^#{1,4}\s+/, ""))}</h4>`;
      } else if (/^[-*•]\s+/.test(line) || /^\d+\.\s+/.test(line)) {
        if (!inList) { html += "<ul>"; inList = true; }
        html += `<li>${inlineFmt(line.replace(/^([-*•]|\d+\.)\s+/, ""))}</li>`;
      } else {
        if (inList) { html += "</ul>"; inList = false; }
        html += `<p>${inlineFmt(line)}</p>`;
      }
    }
    if (inList) html += "</ul>";
    return html;
  }

  function flashCard(id) {
    const el = $(id);
    if (!el) return;
    el.classList.add("active-flash");
    setTimeout(() => el.classList.remove("active-flash"), 1400);
  }

  function spotlight(el) {
    if (!el) return;
    el.classList.add("tour-highlight");
    setTimeout(() => el.classList.remove("tour-highlight"), 2000);
  }

  // ── Navigation & Drawers ────────────────────────────────────────────────
  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".nav-tab").forEach((b) => {
      const on = b.dataset.tab === tab;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tab}`);
    });
    $("active-view-title").textContent = VIEW_TITLES[tab] || "Forecast & Plan";
    $("sidebar").classList.remove("open");
    $("sidebar-backdrop").classList.add("hidden");

    if (tab === "command" && state.forecastChart) setTimeout(() => state.forecastChart.resize(), 40);
    if (tab === "backtest") {
      if (state.backtestChart) setTimeout(() => state.backtestChart.resize(), 40);
      if (!state.backtestLoaded) runBacktest();
    }
    if (tab === "actions") refreshProposals();
  }

  function toggleXray(force) {
    state.xrayOpen = typeof force === "boolean" ? force : !state.xrayOpen;
    $("xray-panel").classList.toggle("open", state.xrayOpen);
    $("xray-panel").setAttribute("aria-hidden", state.xrayOpen ? "false" : "true");
    $("xray-backdrop").classList.toggle("hidden", !state.xrayOpen);
  }

  function toggleCatGuide(force) {
    state.catGuideOpen = typeof force === "boolean" ? force : !state.catGuideOpen;
    $("cat-guide-popover").classList.toggle("hidden", !state.catGuideOpen);
  }

  function handleSunsetStationClick(station) {
    if (station === "clickhouse") {
      window.PixelCat.setStage("clickhouse", "Inspecting live ClickHouse Cloud Occitanie SQL");
      toggleXray(true);
      flashCard("xray-ch");
    } else if (station === "timestral") {
      switchTab("command");
      window.PixelCat.setStage("timestral", "Timestral-209M 4-series Occitanie q10–q90 forecast");
      spotlight($("forecast-card"));
    } else if (station === "mistral") {
      switchTab("command");
      window.PixelCat.setStage("mistral", "Mistral Large 4 Orchestrator & Critic grounding");
      spotlight($("vibe-chat-section"));
    } else if (station === "human_gate") {
      switchTab("actions");
      window.PixelCat.setStage("human_gate", "Named Human Approval Gate · Sandbox exports");
    }
  }

  function runGuidedTour() {
    toggleCatGuide(false);
    window.PixelCat.runGuidedTour(
      [
        {
          stage: "clickhouse",
          label: "1. ClickHouse Cloud serves 25,668 live Occitanie hours",
          delay: 2400,
          action: () => { toggleXray(true); flashCard("xray-ch"); },
        },
        {
          stage: "timestral",
          label: "2. Timestral-209M forecasts Net Load, Wind & Solar (q10–q90)",
          delay: 2600,
          action: () => { toggleXray(false); switchTab("command"); spotlight($("forecast-card")); },
        },
        {
          stage: "mistral",
          label: "3. Mistral agent + Critic ground every number & check the runbook",
          delay: 2600,
          action: () => { spotlight($("vibe-chat-section")); },
        },
        {
          stage: "human_gate",
          label: "4. Pauses here — your YES emits [SANDBOX] .ics & work order!",
          delay: 2800,
          action: () => { switchTab("actions"); },
        },
      ],
      (step) => { if (step.action) step.action(); }
    );
  }

  // ── Weather & KPIs ──────────────────────────────────────────────────────
  function renderWeather(w) {
    if (!w) return;
    state.weather = w;
    $("w-temp").textContent = `${fmtNum(w.temp_c, 1)}°C`;
    $("w-wind").textContent = `${fmtNum(w.wind_100m_ms, 1)} m/s`;
    $("w-cloud").textContent = `${fmtNum(w.cloud_cover_pct, 0)}%`;
  }

  function renderPlanSummary() {
    const plan = state.viewingAlt && state.alternativePlan ? state.alternativePlan : state.recommendedPlan;
    if (!plan) return;
    const isAlt = state.viewingAlt && Boolean(state.alternativePlan);
    $("kpi-slot-tag").textContent = isAlt ? `Alternative Window (${plan.plan_id})` : `Recommended Window (${plan.plan_id})`;
    $("kpi-window").textContent = `${fmtFullDay(plan.window_start)} · ${plan.window_start.slice(11, 16)}–${plan.window_end.slice(11, 16)}`;
    $("kpi-window-sub").textContent = `${state.optimizer?.duration_h || 4}h UTC · ${fmtNum(state.optimizer?.mw || 100)} MW offline`;

    $("kpi-peaks").textContent = `${fmtNum(plan.peak_q50_gw, 2)} / ${fmtNum(plan.peak_q90_gw, 2)} GW`;
    $("kpi-peaks-sub").textContent = `Median q50 vs. upper q90 ceiling`;

    $("kpi-margin").textContent = `+${fmtNum(plan.min_margin_q10_mw, 0)} MW`;
    const gain = Number(state.optimizer?.headroom_gain_vs_midday_mw ?? 0);
    $("kpi-midday-sub").textContent = `${gain >= 0 ? "+" : ""}${fmtNum(gain, 0)} MW vs. habitual midday`;

    const cmpBtn = $("btn-compare-alt");
    cmpBtn.classList.toggle("active", isAlt);
    cmpBtn.textContent = isAlt ? "Back to P1" : state.alternativePlan ? `Compare ${state.alternativePlan.plan_id}` : "No Alt";
    cmpBtn.disabled = !state.alternativePlan;
  }

  // ── Obsidian ECharts 7-Day Occitanie Curve (q10–q90 Band + Yellow Slot) ─
  function renderForecastChart() {
    if (!state.series || !state.series[state.activeSeries]) return;
    const pts = state.series[state.activeSeries].points || [];
    if (!pts.length) return;

    if (!state.forecastChart) {
      state.forecastChart = echarts.init($("forecast-chart"));
    }

    const xs = pts.map((p) => p.ts);
    const q50Gw = pts.map((p) => Number((p.q50 / 1000).toFixed(3)));
    const bandPairs = pts.map((p, idx) => [idx, p.q10 / 1000, p.q90 / 1000]);

    const activePlan = state.viewingAlt && state.alternativePlan ? state.alternativePlan : state.recommendedPlan;
    let markAreaData = [];
    if (activePlan) {
      const sIdx = Math.max(0, Math.min(pts.length - 1, Number(activePlan.start_idx ?? 0)));
      const eIdx = Math.max(sIdx + 1, Math.min(pts.length - 1, Number(activePlan.end_idx ?? sIdx + 4) - 1));
      const labelTitle = state.viewingAlt ? `Alt ${activePlan.plan_id}` : `Proposed ${activePlan.plan_id}`;
      markAreaData = [
        [
          {
            name: labelTitle,
            xAxis: xs[sIdx],
            itemStyle: {
              color: state.viewingAlt ? "rgba(34, 211, 238, 0.22)" : "rgba(250, 255, 105, 0.22)",
              borderColor: state.viewingAlt ? "#22d3ee" : "#faff69",
              borderWidth: 1,
            },
            label: {
              show: true,
              position: "top",
              distance: 5,
              backgroundColor: state.viewingAlt ? "#22d3ee" : "#faff69",
              color: "#0d0d0f",
              fontWeight: 700,
              fontSize: 10.5,
              padding: [3, 8],
              borderRadius: 5,
            },
          },
          { xAxis: xs[eIdx] },
        ],
      ];
    }

    const colorMap = {
      residual_load: { line: "#FAFF69", band: "rgba(255, 130, 5, 0.20)", name: "Net Load (Residual)" },
      consumption: { line: "#FF8205", band: "rgba(255, 130, 5, 0.18)", name: "Consumption" },
      wind: { line: "#22D3EE", band: "rgba(34, 211, 238, 0.18)", name: "Wind Generation" },
      solar: { line: "#FFB800", band: "rgba(255, 184, 0, 0.20)", name: "Solar Generation" },
    };
    const pal = colorMap[state.activeSeries] || colorMap.residual_load;

    state.forecastChart.setOption(
      {
        backgroundColor: "transparent",
        animationDuration: 320,
        grid: { top: 30, right: 14, bottom: 26, left: 52 },
        tooltip: {
          trigger: "axis",
          backgroundColor: "#151519",
          borderColor: "#32323d",
          textStyle: { color: "#f5f5f7", fontSize: 12 },
          formatter: (params) => {
            const i = params[0]?.dataIndex ?? 0;
            const p = pts[i];
            if (!p) return "";
            return (
              `<div style="font-weight:700;margin-bottom:3px;">${esc(p.ts)} UTC</div>` +
              `<div>${esc(pal.name)} q50: <strong style="color:${pal.line};">${fmtNum(p.q50 / 1000, 2)} GW</strong> (${fmtNum(p.q50)} MW)</div>` +
              `<div style="color:#a8a8b3;">q10–q90 range: ${fmtNum(p.q10 / 1000, 2)} – ${fmtNum(p.q90 / 1000, 2)} GW</div>`
            );
          },
        },
        xAxis: {
          type: "category",
          data: xs,
          boundaryGap: false,
          axisLine: { lineStyle: { color: "#282832" } },
          axisTick: { show: false },
          axisLabel: {
            color: "#8b8b98",
            fontSize: 11,
            interval: Math.max(1, Math.floor(pts.length / 7) - 1),
            formatter: (v) => fmtShortDay(v),
          },
        },
        yAxis: {
          type: "value",
          axisLabel: {
            color: "#8b8b98",
            fontSize: 11,
            formatter: (v) => `${Number(v).toFixed(1)} GW`,
          },
          splitLine: { lineStyle: { color: "#1e1e26" } },
        },
        series: [
          {
            name: "q10–q90 Band",
            type: "custom",
            silent: true,
            z: 1,
            renderItem: (_params, api) => {
              if (_params.dataIndex !== 0) return null;
              const up = [];
              const lo = [];
              for (let k = 0; k < bandPairs.length; k++) {
                up.push(api.coord([bandPairs[k][0], bandPairs[k][2]]));
                lo.push(api.coord([bandPairs[k][0], bandPairs[k][1]]));
              }
              return { type: "polygon", shape: { points: up.concat(lo.reverse()) }, style: { fill: pal.band } };
            },
            data: bandPairs,
          },
          {
            name: "Median (q50)",
            type: "line",
            smooth: 0.3,
            showSymbol: false,
            z: 3,
            lineStyle: { color: pal.line, width: 2.4 },
            itemStyle: { color: pal.line },
            data: q50Gw,
            markArea: { silent: true, data: markAreaData },
          },
        ],
      },
      true
    );
  }

  // ── Under the Hood 4-Pillar X-Ray Renderer ──────────────────────────────
  function renderXray(res) {
    if (!res) return;
    const sqls = res.sql_queries || [];
    $("xray-badge-sidebar").textContent = `${sqls.length} SQL`;
    $("xray-ch-meta").textContent = `${sqls.length} queries`;
    $("xray-ch-body").innerHTML = sqls.length
      ? sqls
          .map(
            (q) =>
              `<div class="sql-block"><div class="sql-block-head"><strong>${esc(q.label)}</strong><span>${fmtNum(q.duration_ms, 1)} ms · ${fmtNum(q.rows)} rows</span></div><pre class="sql-code">${esc(q.sql)}</pre></div>`
          )
          .join("")
      : `<div class="empty-note">No SQL logged for this run.</div>`;

    $("xray-ts-meta").textContent = `${fmtNum(res.forecast_latency_ms, 0)} ms · 4×${res.horizon_h}h`;
    const fids = Object.entries(res.forecast_ids || {})
      .map(([k, v]) => `<div><code>${esc(k)}</code> → <code>${esc(v)}</code></div>`)
      .join("");
    $("xray-ts-body").innerHTML = `
      <div class="mono-sm">Origin: <strong>${esc(res.origin)} UTC</strong> · Horizon: <strong>${res.horizon_h}h</strong></div>
      <div class="mono-sm" style="margin-top:6px;">${fids}</div>
    `;

    const chist = res.critic_history || [];
    const lastVerdict = chist[chist.length - 1];
    $("xray-ml-meta").textContent = lastVerdict?.passed
      ? `PASS · Loop ${lastVerdict.loop}`
      : `FLAGGED · Loop ${lastVerdict?.loop || 1}`;

    const loopsHtml = chist
      .map((c) => {
        const cls = c.passed ? "critic-pill-pass" : "critic-pill-warn";
        const mis = (c.mismatches || []).map((m) => `<li style="color:#fbbf24;">${esc(m)}</li>`).join("");
        return `<div style="margin-bottom:8px;padding-bottom:8px;border-bottom:1px solid #222229;">
          <span class="critic-status-pill ${cls}">Loop ${c.loop}: ${c.passed ? "PASS" : "REJECTED"}${c.injected_test ? " (Injected Test)" : ""}</span>
          <div style="margin-top:4px;font-size:12px;">${esc(c.summary)}</div>
          ${mis ? `<ul style="margin:4px 0 0 16px;font-size:11.5px;">${mis}</ul>` : ""}
        </div>`;
      })
      .join("");

    const cites = (res.choice?.numbers_cited || [])
      .map((c) => `<code>${esc(c.value)} ${esc(c.unit || "")} (${esc(c.source_ref || "")})</code>`)
      .join(" · ");

    $("xray-ml-body").innerHTML =
      loopsHtml +
      (cites ? `<div class="muted-sm" style="margin-top:6px;"><strong>Cited numbers:</strong> ${cites}</div>` : "");

    $("xray-lf-meta").textContent = `${fmtNum(res.total_tokens)} tok · ${fmtUsd(res.cost_usd)}`;
    const callsHtml = (res.llm_calls || [])
      .map(
        (c) =>
          `<div class="mono-sm" style="margin-bottom:4px;"><strong>${esc(c.span)}</strong> · ${esc(c.model)} · ${fmtNum(c.total_tokens)} tok · ${fmtUsd(c.cost_usd)} · ${fmtNum(c.latency_ms, 0)} ms</div>`
      )
      .join("");
    const traceBtn = res.trace_url
      ? `<div style="margin-top:8px;"><a class="btn-dl-pill" href="${esc(res.trace_url)}" target="_blank" rel="noopener">Open Live Trace in Langfuse Cloud ↗</a></div>`
      : "";
    $("xray-lf-body").innerHTML = `
      <div class="mono-sm" style="margin-bottom:6px;">Run <strong>${esc(res.run_id)}</strong> · Grounding Score: <strong>${res.grounding_pass_rate ?? 1}</strong> · Total: <strong>${fmtUsd(res.cost_usd)}</strong></div>
      ${callsHtml}
      ${traceBtn}
    `;
  }

  // ── Chat Message Helpers ────────────────────────────────────────────────
  function hideWelcome() {
    const w = $("chat-welcome");
    if (w) w.classList.add("hidden");
  }

  function scrollChatBottom() {
    const box = $("chat-messages");
    if (box) box.scrollTop = box.scrollHeight;
  }

  function appendUserBubble(text) {
    hideWelcome();
    const div = document.createElement("div");
    div.className = "msg msg-user";
    div.innerHTML = `<div class="msg-bubble">${esc(text)}</div>`;
    $("chat-messages").appendChild(div);
    scrollChatBottom();
  }

  function createAssistantBubble() {
    hideWelcome();
    const div = document.createElement("div");
    div.className = "msg msg-agent";
    div.innerHTML = `<div class="msg-bubble"></div>`;
    $("chat-messages").appendChild(div);
    scrollChatBottom();
    return div.querySelector(".msg-bubble");
  }

  function getSelectedJob() {
    const raw = $("equipment-select").value || "J01|Toulouse CCGT Unit 1|100|4";
    const [job_id, asset] = raw.split("|");
    return {
      job_id: job_id || "J01",
      asset: asset || "Toulouse CCGT Unit 1",
      mw: Number($("mw-select").value || 100),
      duration_h: Number($("duration-select").value || 4),
      horizon_h: Number(state.horizonH || 168),
    };
  }

  // ── Full 5-Agent Occitanie Pipeline via SSE + Live Pixel Cat Motion ─────
  async function runPlanningPipeline(injectMismatch = false) {
    if (state.streaming) return;
    state.streaming = true;
    state.viewingAlt = false;
    switchTab("command");

    const job = getSelectedJob();
    const userPrompt = injectMismatch
      ? `[Critic Catch Test] Propose safest ${job.duration_h}h window for ${job.asset} (${job.mw} MW) with +420 MW Loop-1 mismatch injection`
      : `Find safest ${job.duration_h}h maintenance window for ${job.asset} (${job.mw} MW offline, ${job.horizon_h}h horizon)`;
    appendUserBubble(userPrompt);

    const bubble = createAssistantBubble();
    bubble.innerHTML = `
      <div class="handoff-strip">
        <span class="handoff-chip running" data-h="orchestrator">1. Orchestrator</span>
        <span class="handoff-chip" data-h="forecaster">2. Timestral-209M</span>
        <span class="handoff-chip" data-h="risk">3. Risk &amp; Weather</span>
        <span class="handoff-chip" data-h="planner">4. Optimizer</span>
        <span class="handoff-chip" data-h="critic">5. Critic Gate</span>
      </div>
      <div class="live-status-line muted-sm">Starting 5-agent Occitanie pipeline...</div>
      <div class="answer-body"></div>
    `;

    const statusLine = bubble.querySelector(".live-status-line");
    const answerBody = bubble.querySelector(".answer-body");
    const setChip = (step, cls) => {
      const el = bubble.querySelector(`.handoff-chip[data-h="${step}"]`);
      if (el) el.className = `handoff-chip ${cls}`;
    };

    $("btn-analyze-window").disabled = true;
    $("btn-test-critic-catch").disabled = true;
    $("xray-live-indicator").textContent = "LIVE";
    $("xray-top-dot").classList.remove("hidden");
    window.PixelCat.setStage("clickhouse", "Querying 25,668 live Occitanie hours in ClickHouse...");

    try {
      const resp = await fetch("/api/analyze/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...job, inject_mismatch: injectMismatch }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let finalRes = null;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const chunks = buf.split("\n\n");
        buf = chunks.pop() || "";

        for (const chunk of chunks) {
          let ev = "message";
          let dataStr = "";
          for (const line of chunk.split("\n")) {
            if (line.startsWith("event:")) ev = line.slice(6).trim();
            if (line.startsWith("data:")) dataStr += line.slice(5).trim();
          }
          if (!dataStr) continue;
          let parsed = {};
          try { parsed = JSON.parse(dataStr); } catch { continue; }

          if (ev === "agent") {
            statusLine.textContent = parsed.label || "";
            setChip(parsed.step, parsed.status === "done" ? "done" : "running");
            if (parsed.step === "forecaster") {
              window.PixelCat.setStage("timestral", parsed.label || "Running Timestral-209M...");
            } else if (parsed.step === "orchestrator" || parsed.step === "critic") {
              window.PixelCat.setStage("mistral", parsed.label || "Mistral Large 4 + Critic checking numbers...");
            }
          } else if (ev === "result") {
            finalRes = parsed;
          } else if (ev === "error") {
            throw new Error(parsed.message || "Pipeline failed");
          }
        }
      }

      if (finalRes) {
        state.lastRun = finalRes;
        state.origin = finalRes.origin;
        state.series = finalRes.series;
        state.optimizer = finalRes.optimizer;
        state.recommendedPlan = finalRes.recommended_plan;
        state.alternativePlan = finalRes.alternative_plan;

        renderWeather(finalRes.weather);
        renderPlanSummary();
        renderForecastChart();
        renderXray(finalRes);

        const hadCatch = (finalRes.critic_history || []).some((c) => !c.passed);
        if (hadCatch) setChip("critic", "caught");
        statusLine.remove();

        const plan = finalRes.recommended_plan;
        const choice = finalRes.choice || {};
        const gain = Number(finalRes.optimizer?.headroom_gain_vs_midday_mw ?? 0);

        const criticBadge = hadCatch
          ? `<span class="critic-status-pill critic-pill-warn">Critic Caught Loop-1 Mismatch → Re-planned &amp; Passed Loop ${finalRes.critic_history.length}</span>`
          : `<span class="critic-status-pill critic-pill-pass">Critic Grounding &amp; Runbook PASS (Loop 1)</span>`;

        const reasonsHtml = (choice.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("");
        const traceLink = finalRes.trace_url
          ? `<a class="text-link" href="${esc(finalRes.trace_url)}" target="_blank" rel="noopener">Langfuse Trace ↗</a>`
          : "";

        answerBody.innerHTML = `
          <p><strong>${esc(choice.headline || "Recommended Occitanie window ready for validation")}</strong></p>
          ${reasonsHtml ? `<ul>${reasonsHtml}</ul>` : ""}

          <div class="inline-proposal-card" id="inline-prop-${esc(finalRes.proposal_id)}">
            <div class="inline-proposal-head">
              <strong>${esc(job.asset)} · ${esc(finalRes.proposal_id)}</strong>
              ${criticBadge}
            </div>
            <div class="inline-proposal-grid">
              <div><div class="q-metric-label">Window (UTC)</div><div class="mono-sm"><strong>${esc(plan.window_start)}</strong> → ${esc(plan.window_end.slice(11, 16))}</div></div>
              <div><div class="q-metric-label">Peak q50 / q90</div><div class="mono-sm"><strong>${fmtNum(plan.peak_q50_gw, 2)}</strong> / ${fmtNum(plan.peak_q90_gw, 2)} GW</div></div>
              <div><div class="q-metric-label">Margin q10</div><div class="mono-sm accent-green"><strong>+${fmtNum(plan.min_margin_q10_mw, 0)} MW</strong> (${gain >= 0 ? "+" : ""}${fmtNum(gain, 0)} vs midday)</div></div>
            </div>
            <div class="inline-approval-inputs">
              <input type="text" class="inl-approver" value="Claire Moreau — Occitanie Ops" placeholder="Approver name" />
              <input type="text" class="inl-reason" value="Verified q90 headroom &amp; Critic check" placeholder="Note" />
              <button type="button" class="btn-ch-primary btn-sm inl-approve-btn">Approve &amp; Emit Sandbox</button>
              <button type="button" class="btn-ghost-sm inl-reject-btn">Reject</button>
            </div>
            <div class="inl-result"></div>
          </div>

          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:8px;flex-wrap:wrap;">
            <span class="cost-pill">${fmtNum(finalRes.total_tokens)} tok · ${fmtUsd(finalRes.cost_usd)} est.</span>
            <div style="display:flex;gap:10px;align-items:center;">
              <button type="button" class="btn-ghost-sm open-xray-inline">Inspect SQL &amp; Critic</button>
              ${traceLink}
            </div>
          </div>
        `;

        const cardEl = answerBody.querySelector(`#inline-prop-${finalRes.proposal_id}`);
        cardEl.querySelector(".inl-approve-btn").addEventListener("click", () => {
          const appr = cardEl.querySelector(".inl-approver").value.trim() || "Occitanie Coordinator";
          const rsn = cardEl.querySelector(".inl-reason").value.trim();
          decideProposal(finalRes.proposal_id, appr, "approve", rsn, cardEl.querySelector(".inl-result"), cardEl.querySelector(".inline-approval-inputs"));
        });
        cardEl.querySelector(".inl-reject-btn").addEventListener("click", () => {
          const appr = cardEl.querySelector(".inl-approver").value.trim() || "Occitanie Coordinator";
          const rsn = cardEl.querySelector(".inl-reason").value.trim();
          decideProposal(finalRes.proposal_id, appr, "reject", rsn, cardEl.querySelector(".inl-result"), cardEl.querySelector(".inline-approval-inputs"));
        });
        answerBody.querySelector(".open-xray-inline").addEventListener("click", () => toggleXray(true));

        window.PixelCat.setStage("human_gate", `Paused at Human Gate — ${finalRes.proposal_id} awaits your YES!`);
        refreshProposals();
        scrollChatBottom();
      }
    } catch (err) {
      statusLine.textContent = `Error: ${err.message}`;
      window.PixelCat.setStage("idle", "Pipeline error — check logs");
    } finally {
      state.streaming = false;
      $("btn-analyze-window").disabled = false;
      $("btn-test-critic-catch").disabled = false;
      $("xray-live-indicator").textContent = "READY";
      $("xray-top-dot").classList.add("hidden");
    }
  }

  // ── Grounded Occitanie Q&A Chat via /api/chat ───────────────────────────
  async function sendChatQuestion(text) {
    const clean = text.trim();
    if (!clean || state.streaming) return;

    // Smart intent shortcut: if user asks to run/plan or test critic catch, launch full 5-agent pipeline!
    if (/critic\s*catch|mismatch|inject/i.test(clean)) {
      runPlanningPipeline(true);
      return;
    }
    if (/^(plan|propose|analyze|schedule)\b/i.test(clean)) {
      runPlanningPipeline(false);
      return;
    }

    state.streaming = true;
    appendUserBubble(clean);
    const bubble = createAssistantBubble();
    bubble.innerHTML = `<span class="muted-sm">Mistral Large 4 reasoning over live Occitanie Timestral-209M forecast...</span>`;
    window.PixelCat.setStage("mistral", "Mistral Large 4 answering from grounded Occitanie data...");

    const job = getSelectedJob();
    const ctx = {
      origin_utc: state.origin,
      horizon_h: state.horizonH,
      weather_6pt_occitanie: state.weather,
      recommended_plan_p1: state.recommendedPlan,
      alternative_plan_p2: state.alternativePlan,
      habitual_midday_baseline: state.optimizer?.habitual_midday_baseline || null,
      headroom_gain_vs_midday_mw: state.optimizer?.headroom_gain_vs_midday_mw ?? null,
      supply_assumption_note: state.optimizer?.supply_assumption_note || "",
      last_critic_history: state.lastRun?.critic_history || [],
    };

    try {
      const resp = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: clean,
          asset: job.asset,
          mw: job.mw,
          duration_h: job.duration_h,
          horizon_h: job.horizon_h,
          context_summary: ctx,
        }),
      });
      if (!resp.ok) throw new Error(await resp.text());
      const data = await resp.json();
      const traceLink = data.trace_url
        ? `<a class="text-link" href="${esc(data.trace_url)}" target="_blank" rel="noopener">Langfuse Trace ↗</a>`
        : "";
      bubble.innerHTML =
        renderMarkdown(data.reply) +
        `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:8px;">
          <span class="cost-pill">${esc(data.model)} · ${fmtNum(data.total_tokens)} tok · ${fmtUsd(data.cost_usd)}</span>
          ${traceLink}
        </div>`;
      window.PixelCat.setStage("done", "Grounded reply logged to Langfuse Cloud");
      scrollChatBottom();
    } catch (err) {
      bubble.innerHTML = `<span class="accent-red">Chat error: ${esc(err.message)}</span>`;
    } finally {
      state.streaming = false;
    }
  }

  // ── Named Human Approval + Sandbox Actions + Pixel Cat Gate Celebration ─
  async function decideProposal(proposalId, approver, decision, reason, resultContainer, controlsContainer) {
    try {
      const resp = await fetch(`/api/proposals/${encodeURIComponent(proposalId)}/decide`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ approver, decision, reason }),
      });
      if (!resp.ok) throw new Error(await resp.text());
      const data = await resp.json();

      if (decision === "approve") {
        window.PixelCat.celebrate(`Approved by ${data.approver} — [SANDBOX] .ics & work order ready!`);
        if (controlsContainer) controlsContainer.classList.add("hidden");
        if (resultContainer) {
          const ics = data.sandbox_actions?.ics_filename;
          const wo = data.sandbox_actions?.work_order_filename;
          resultContainer.innerHTML = `
            <div style="margin-top:6px;color:#34d399;font-size:12px;font-weight:600;">
              Approved by ${esc(data.approver)} · Append-only ClickHouse logged · Langfuse expert_approval = 1.0
            </div>
            <div class="sandbox-dl-row">
              ${ics ? `<a class="btn-dl-pill" href="/api/sandbox/${encodeURIComponent(ics)}" download>Download [SANDBOX] .ics</a>` : ""}
              ${wo ? `<a class="btn-dl-pill" href="/api/sandbox/${encodeURIComponent(wo)}" download>Download Work Order .json</a>` : ""}
            </div>
          `;
        }
      } else {
        window.PixelCat.setStage("idle", `Proposal ${proposalId} rejected by ${data.approver}`);
        if (controlsContainer) controlsContainer.classList.add("hidden");
        if (resultContainer) {
          resultContainer.innerHTML = `<div style="margin-top:6px;color:#f87171;font-size:12px;">Rejected by ${esc(data.approver)} · Langfuse expert_approval = 0.0</div>`;
        }
      }
      refreshProposals();
    } catch (err) {
      alert("Decision error: " + err.message);
    }
  }

  // ── Tab 3: Human Approvals Ledger ───────────────────────────────────────
  async function refreshProposals() {
    try {
      const resp = await fetch("/api/proposals?limit=40");
      if (!resp.ok) return;
      const data = await resp.json();
      const items = data.proposals || [];
      state.proposals = items;

      const pending = items.filter((p) => p.status === "proposed" || p.status === "needs_review");
      const completed = items.filter((p) => p.status === "executed" || p.status === "rejected");
      const executed = items.filter((p) => p.status === "executed");

      $("ap-kpi-pending").textContent = String(pending.length);
      $("ap-kpi-approved").textContent = String(executed.length);
      $("pending-queue-count").textContent = String(pending.length);
      $("completed-count").textContent = String(completed.length);

      const badge = $("pending-actions-badge");
      badge.textContent = String(pending.length);
      badge.classList.toggle("hidden", pending.length === 0);

      if (items.length) {
        const avgM = items.reduce((a, b) => a + Number(b.margin_q10_mw || 0), 0) / items.length;
        $("ap-kpi-margin").textContent = `+${fmtNum(avgM, 0)} MW`;
      }

      if (!pending.length) {
        $("pending-cards-list").innerHTML = `<div class="card empty-queue-card">No pending proposals right now — click "Analyze &amp; Propose" or "Test Critic Catch" to test the Human Gate.</div>`;
      } else {
        $("pending-cards-list").innerHTML = pending
          .map(
            (p) => `
            <div class="queue-card" data-pid="${esc(p.proposal_id)}">
              <div class="queue-card-top">
                <div class="queue-card-title-row">
                  <span class="zone-chip-lg">${esc(p.plan_id)} · ${esc(p.job_id)}</span>
                  <span class="queue-card-title">${esc(p.asset)} (${fmtNum(p.mw)} MW · ${p.duration_h}h)</span>
                </div>
                <span class="critic-status-pill ${p.critic_pass ? "critic-pill-pass" : "critic-pill-warn"}">
                  ${p.critic_pass ? "Critic Grounding PASS" : "Needs Review"}
                </span>
              </div>
              <div class="queue-metrics-row">
                <div class="q-metric">
                  <span class="q-metric-label">Proposed Window (UTC)</span>
                  <span class="q-metric-val">${esc(p.window_start)} → ${esc(p.window_end.slice(11, 16))}</span>
                  <span class="q-metric-sub">${esc(p.proposal_id)}</span>
                </div>
                <div class="q-metric">
                  <span class="q-metric-label">Peak q50 / q90</span>
                  <span class="q-metric-val">${fmtNum(p.peak_q50_mw / 1000, 2)} / ${fmtNum(p.peak_q90_mw / 1000, 2)} GW</span>
                  <span class="q-metric-sub">Timestral-209M net load</span>
                </div>
                <div class="q-metric">
                  <span class="q-metric-label">Worst-Case Margin q10</span>
                  <span class="q-metric-val accent-green">+${fmtNum(p.margin_q10_mw, 0)} MW</span>
                  <span class="q-metric-sub">Cost: ${fmtUsd(p.cost_usd)}</span>
                </div>
              </div>
              <div class="queue-critic-line">${esc(p.reasoning || p.critic_summary)}</div>
              <div class="queue-decision-bar">
                <input type="text" class="queue-note-input q-approver" value="Claire Moreau — Occitanie Ops" placeholder="Approver name" style="max-width:220px;" />
                <input type="text" class="queue-note-input q-reason" value="Verified headroom &amp; Critic check" placeholder="Approval note..." />
                <div class="queue-actions-btns">
                  <button type="button" class="btn-ghost-sm q-reject">Reject</button>
                  <button type="button" class="btn-ch-primary btn-sm q-approve">Approve &amp; Emit Sandbox</button>
                </div>
              </div>
            </div>`
          )
          .join("");

        document.querySelectorAll(".queue-card").forEach((card) => {
          const pid = card.dataset.pid;
          card.querySelector(".q-approve").addEventListener("click", () => {
            decideProposal(pid, card.querySelector(".q-approver").value, "approve", card.querySelector(".q-reason").value);
          });
          card.querySelector(".q-reject").addEventListener("click", () => {
            decideProposal(pid, card.querySelector(".q-approver").value, "reject", card.querySelector(".q-reason").value);
          });
        });
      }

      if (!completed.length) {
        $("actions-table-body").innerHTML = `<tr><td colspan="6" class="empty-cell">No completed proposals yet.</td></tr>`;
      } else {
        $("actions-table-body").innerHTML = completed
          .map((p) => {
            const exportsHtml =
              p.status === "executed"
                ? `<div class="sandbox-dl-row" style="margin:0;">
                     <a class="btn-dl-pill" href="/api/sandbox/${encodeURIComponent(p.ics_file)}" download>.ics</a>
                     <a class="btn-dl-pill" href="/api/sandbox/${encodeURIComponent(p.work_order_file)}" download>WO JSON</a>
                   </div>`
                : `<span class="muted-sm">—</span>`;
            const lf = p.trace_url ? `<a class="text-link" href="${esc(p.trace_url)}" target="_blank" rel="noopener">Langfuse ↗</a>` : "—";
            return `
              <tr>
                <td><strong>${esc(p.asset)}</strong><div class="receipt-code">${esc(p.proposal_id)} · ${fmtNum(p.mw)} MW · ${p.duration_h}h</div></td>
                <td class="mono-sm nowrap-cell">${esc(p.window_start)} → ${esc(p.window_end.slice(11, 16))}</td>
                <td class="mono-sm accent-green"><strong>+${fmtNum(p.margin_q10_mw, 0)} MW</strong></td>
                <td>
                  <span class="critic-status-pill ${p.status === "executed" ? "critic-pill-pass" : "critic-pill-warn"}">${esc(p.status.toUpperCase())}</span>
                  <div class="muted-sm" style="margin-top:2px;">${esc(p.approver || "—")}</div>
                </td>
                <td><span class="cost-pill">${fmtUsd(p.cost_usd)}</span><div style="margin-top:3px;">${lf}</div></td>
                <td>${exportsHtml}</td>
              </tr>`;
          })
          .join("");
      }
    } catch (err) {
      console.error("refreshProposals error:", err);
    }
  }

  // ── Tab 2: Strictly Post-Oct-15 Held-Out Backtest ───────────────────────
  async function runBacktest() {
    const btn = $("btn-run-backtest");
    btn.disabled = true;
    btn.textContent = "Running Timestral-209M...";
    window.PixelCat.setStage("timestral", "Evaluating Timestral-209M on post–Oct 15 unseen Occitanie weeks...");
    try {
      const resp = await fetch("/api/backtest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          horizon_h: Number($("bt-horizon").value || 168),
          job_duration_h: Number($("bt-dur").value || 6),
          job_mw: Number($("bt-mw").value || 150),
          stride_days: Number($("bt-stride").value || 4),
        }),
      });
      if (!resp.ok) throw new Error(await resp.text());
      const d = await resp.json();
      state.backtestLoaded = true;
      renderBacktest(d);
      window.PixelCat.setStage("done", `Post–Oct 15 Proof: +${fmtNum(d.headline?.pinball_gain_vs_cal8_pct, 1)}% pinball gain!`);
    } catch (err) {
      alert("Backtest error: " + err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Run Proof Test";
    }
  }

  function renderBacktest(d) {
    const h = d.headline || {};
    $("bt-pinball-gain").textContent = `${h.pinball_gain_vs_cal8_pct >= 0 ? "+" : ""}${fmtNum(h.pinball_gain_vs_cal8_pct, 1)}%`;
    $("bt-pinball-sub").textContent = `Timestral ${fmtNum(h.timestral_mean_pinball, 1)} vs Cal-8w ${fmtNum(h.calendar8w_mean_pinball, 1)} MW`;
    $("bt-coverage").textContent = `${fmtNum(h.coverage_pct, 1)}%`;
    $("bt-regret-saved").textContent = `${h.regret_reduction_mw >= 0 ? "+" : ""}${fmtNum(h.regret_reduction_mw, 0)} MW`;
    $("bt-regret-sub").textContent = `Timestral ${fmtNum(h.timestral_regret_mw, 0)} vs Cal-8w ${fmtNum(h.calendar8w_regret_mw, 0)} MW regret`;
    $("bt-origins").textContent = `${d.origins_evaluated} origins`;
    $("bt-origins-sub").textContent = `${d.origin_window} · ${d.elapsed_s}s`;
    $("bt-chart-title").textContent = `Latest Unseen Week (Origin ${d.sample_origin}) — Actual vs. Timestral-209M vs. Calendar 8w`;
    $("bt-limits-note").textContent = d.limits_note || "";

    if (d.trace_url) {
      $("bt-trace-link").href = d.trace_url;
      $("bt-trace-link").classList.remove("hidden");
    }

    if (!state.backtestChart) state.backtestChart = echarts.init($("backtest-chart"));
    const ss = d.sample_series || [];
    const xs = ss.map((p) => p.ts);
    const bandPairs = ss.map((p, idx) => [idx, p.tim_q10 / 1000, p.tim_q90 / 1000]);

    state.backtestChart.setOption(
      {
        backgroundColor: "transparent",
        tooltip: { trigger: "axis", backgroundColor: "#151519", borderColor: "#32323d", textStyle: { color: "#f5f5f7", fontSize: 12 } },
        legend: { top: 0, right: 8, textStyle: { color: "#a8a8b3", fontSize: 11.5 } },
        grid: { top: 34, right: 14, bottom: 26, left: 52 },
        xAxis: {
          type: "category",
          data: xs,
          boundaryGap: false,
          axisLine: { lineStyle: { color: "#282832" } },
          axisLabel: { color: "#8b8b98", fontSize: 11, interval: Math.max(1, Math.floor(xs.length / 7) - 1), formatter: (v) => fmtShortDay(v) },
        },
        yAxis: {
          type: "value",
          axisLabel: { color: "#8b8b98", fontSize: 11, formatter: (v) => `${Number(v).toFixed(1)} GW` },
          splitLine: { lineStyle: { color: "#1e1e26" } },
        },
        series: [
          {
            name: "Timestral q10–q90",
            type: "custom",
            silent: true,
            renderItem: (_params, api) => {
              if (_params.dataIndex !== 0) return null;
              const up = [];
              const lo = [];
              for (let k = 0; k < bandPairs.length; k++) {
                up.push(api.coord([bandPairs[k][0], bandPairs[k][2]]));
                lo.push(api.coord([bandPairs[k][0], bandPairs[k][1]]));
              }
              return { type: "polygon", shape: { points: up.concat(lo.reverse()) }, style: { fill: "rgba(250, 255, 105, 0.14)" } };
            },
            data: bandPairs,
          },
          {
            name: "Actual Occitanie",
            type: "line",
            showSymbol: false,
            lineStyle: { color: "#FFFFFF", width: 2.3 },
            data: ss.map((p) => Number((p.actual / 1000).toFixed(3))),
          },
          {
            name: "Timestral-209M q50",
            type: "line",
            showSymbol: false,
            lineStyle: { color: "#FAFF69", width: 2.1 },
            data: ss.map((p) => Number((p.tim_q50 / 1000).toFixed(3))),
          },
          {
            name: "Calendar 8w Baseline",
            type: "line",
            showSymbol: false,
            lineStyle: { color: "#FF5A00", width: 1.7, type: "dashed" },
            data: ss.map((p) => Number((p.cal8_q50 / 1000).toFixed(3))),
          },
        ],
      },
      true
    );
    setTimeout(() => state.backtestChart.resize(), 40);

    // Top 3 Worst Misses
    const misses = d.worst_misses || [];
    $("bt-honesty-summary").textContent = `Audited ${d.horizon_h} strictly unseen hours from ${d.sample_origin} — showing the 3 largest median misses and whether Timestral's q90 ceiling still protected the schedule.`;
    $("bt-misses-body").innerHTML = misses
      .map(
        (m) => `
        <tr>
          <td class="mono-sm nowrap-cell">${esc(m.ts)}</td>
          <td class="mono-sm"><strong>${fmtNum(m.actual_mw, 0)} MW</strong></td>
          <td class="mono-sm">${fmtNum(m.pred_q50_mw, 0)} MW</td>
          <td class="mono-sm">${fmtNum(m.pred_q90_mw, 0)} MW</td>
          <td class="mono-sm accent-orange">${m.error_mw >= 0 ? "+" : ""}${fmtNum(m.error_mw, 0)} MW</td>
          <td><span class="critic-status-pill ${m.covered_by_q90 ? "critic-pill-pass" : "critic-pill-warn"}">${m.covered_by_q90 ? "Buffered by q90" : "Exceeded q90"}</span></td>
          <td style="font-size:12px;">${esc(m.why_missed)}</td>
        </tr>`
      )
      .join("");

    // 6-Policy Decision Replay
    $("bt-decision-body").innerHTML = (d.decision_table || [])
      .map(
        (r) => `
        <tr class="${r.is_ours ? "ours-row-dark" : ""}">
          <td>${esc(r.policy_name)}</td>
          <td class="mono-sm">${fmtNum(r.mean_realized_peak_mw, 0)} MW</td>
          <td class="mono-sm">${fmtNum(r.mean_regret_vs_oracle_mw, 0)} MW</td>
          <td class="mono-sm">${fmtNum(r.tightest_decile_mwh, 0)} MWh</td>
        </tr>`
      )
      .join("");

    // Forecast Skill
    const names = {
      timestral_209m: "Timestral-209M (Ours)",
      calendar_8w: "Calendar 8-Week Rule",
      calendar_52w: "Calendar 52-Week Rule",
      seasonal_naive: "Seasonal-Naive (t − 168h)",
    };
    $("bt-forecast-body").innerHTML = Object.entries(d.forecast_scores || {})
      .map(
        ([k, s]) => `
        <tr class="${k === "timestral_209m" ? "ours-row-dark" : ""}">
          <td>${esc(names[k] || k)}</td>
          <td class="mono-sm"><strong>${fmtNum(s.mean_pinball, 1)} MW</strong></td>
          <td class="mono-sm">${fmtNum(s.pinball_q10, 1)}</td>
          <td class="mono-sm">${fmtNum(s.pinball_q50, 1)}</td>
          <td class="mono-sm">${fmtNum(s.pinball_q90, 1)}</td>
          <td class="mono-sm">${fmtNum(s.mae_mw, 0)} MW</td>
          <td class="mono-sm">${fmtNum(s.coverage_pct, 1)}%</td>
        </tr>`
      )
      .join("");
  }

  // ── Tab 4: Job Book & Runbook ───────────────────────────────────────────
  function ensureOption(sel, val, label) {
    const sv = String(Math.round(Number(val)));
    if (![...sel.options].some((o) => o.value === sv)) {
      const o = document.createElement("option");
      o.value = sv;
      o.textContent = label;
      sel.appendChild(o);
    }
    sel.value = sv;
  }

  function renderJobBook(jobs, runbook) {
    if (jobs && jobs.length) {
      $("equipment-select").innerHTML = jobs
        .map(
          (j) => `<option value="${esc(j.job_id)}|${esc(j.asset)}|${esc(j.mw)}|${esc(j.duration_h)}">${esc(j.asset)} (${esc(j.job_id)})</option>`
        )
        .join("");

      $("jobbook-table-body").innerHTML = jobs
        .map(
          (j) => `
          <tr>
            <td class="mono-sm">${esc(j.job_id)}</td>
            <td><strong>${esc(j.asset)}</strong><div class="muted-sm">${esc(j.notes || j.category)}</div></td>
            <td class="mono-sm">${fmtNum(j.mw)} MW</td>
            <td class="mono-sm">${j.duration_h}h</td>
            <td>${esc(j.habitual_slot)}</td>
            <td><button class="btn-outline-sm load-job-btn" data-val="${esc(j.job_id)}|${esc(j.asset)}|${esc(j.mw)}|${esc(j.duration_h)}">Load &amp; Plan →</button></td>
          </tr>`
        )
        .join("");

      document.querySelectorAll(".load-job-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const v = btn.dataset.val;
          const [, , mw, dur] = v.split("|");
          $("equipment-select").value = v;
          ensureOption($("mw-select"), mw, `${mw} MW`);
          ensureOption($("duration-select"), dur, `${dur} hours`);
          switchTab("command");
          runPlanningPipeline(false);
        });
      });
    }
    if (runbook) $("runbook-pre").textContent = runbook;
  }

  // ── Fast Zero-LLM Bootstrap Refresh ─────────────────────────────────────
  async function refreshBootstrapPreview() {
    const job = getSelectedJob();
    window.PixelCat.setStage("timestral", `Updating Timestral-209M preview (${job.horizon_h}h)...`);
    try {
      const qs = new URLSearchParams({
        asset: job.asset,
        job_id: job.job_id,
        mw: String(job.mw),
        duration_h: String(job.duration_h),
        horizon_h: String(job.horizon_h),
      });
      const resp = await fetch(`/api/bootstrap?${qs}`);
      if (!resp.ok) return;
      const b = await resp.json();
      state.origin = b.origin;
      state.series = b.series;
      state.optimizer = b.optimizer;
      state.recommendedPlan = b.recommended_plan;
      state.alternativePlan = b.alternative_plan;
      renderWeather(b.weather);
      renderPlanSummary();
      renderForecastChart();
      window.PixelCat.setStage("idle", "Click me for Occitanie's plain-English guide");
    } catch (err) {
      console.error("Bootstrap error:", err);
    }
  }

  function renderStarters() {
    const arrowSvg = `<svg class="ui-icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>`;
    $("starter-grid").innerHTML = STARTER_PROMPTS.map(
      (s, i) => `
      <button type="button" class="starter-row" data-idx="${i}">
        <span class="starter-text">
          <span class="starter-label">${esc(s.label)}</span>
          <span class="starter-preview">${esc(s.desc)}</span>
        </span>
        ${arrowSvg}
      </button>`
    ).join("");

    document.querySelectorAll(".starter-row").forEach((btn) => {
      btn.addEventListener("click", () => {
        const s = STARTER_PROMPTS[Number(btn.dataset.idx)];
        if (s.kind === "plan") runPlanningPipeline(false);
        else if (s.kind === "catch") runPlanningPipeline(true);
        else sendChatQuestion(s.label);
      });
    });
  }

  // ── Boot & Event Listeners ──────────────────────────────────────────────
  async function boot() {
    window.PixelCat.init({
      onCatClick: () => toggleCatGuide(),
      onStationSelect: (st) => handleSunsetStationClick(st),
    });

    renderStarters();

    // Navigation & drawers
    document.querySelectorAll(".nav-tab").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
    $("toggle-xray").addEventListener("click", () => toggleXray());
    $("toggle-xray-sidebar").addEventListener("click", () => toggleXray());
    $("btn-close-xray").addEventListener("click", () => toggleXray(false));
    $("xray-backdrop").addEventListener("click", () => toggleXray(false));
    $("btn-open-cat-guide").addEventListener("click", () => toggleCatGuide());
    $("welcome-cat-btn").addEventListener("click", () => toggleCatGuide());
    $("btn-close-cat-guide").addEventListener("click", () => toggleCatGuide(false));
    $("btn-cat-tour").addEventListener("click", runGuidedTour);
    $("btn-cat-catch").addEventListener("click", () => { toggleCatGuide(false); runPlanningPipeline(true); });
    $("btn-cat-xray").addEventListener("click", () => { toggleCatGuide(false); toggleXray(true); });
    $("btn-menu-toggle").addEventListener("click", () => {
      $("sidebar").classList.toggle("open");
      $("sidebar-backdrop").classList.toggle("hidden");
    });
    $("sidebar-backdrop").addEventListener("click", () => {
      $("sidebar").classList.remove("open");
      $("sidebar-backdrop").classList.add("hidden");
    });

    // Series & Horizon controls
    document.querySelectorAll("#series-switcher .zone-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.activeSeries = btn.dataset.series;
        document.querySelectorAll("#series-switcher .zone-pill").forEach((b) => b.classList.toggle("active", b === btn));
        renderForecastChart();
      });
    });

    document.querySelectorAll("#horizon-control .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.horizonH = Number(btn.dataset.hours || 168);
        document.querySelectorAll("#horizon-control .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        refreshBootstrapPreview();
      });
    });

    $("equipment-select").addEventListener("change", () => {
      const parts = $("equipment-select").value.split("|");
      if (parts.length >= 4) {
        ensureOption($("mw-select"), parts[2], `${parts[2]} MW`);
        ensureOption($("duration-select"), parts[3], `${parts[3]} hours`);
      }
      refreshBootstrapPreview();
    });
    $("mw-select").addEventListener("change", refreshBootstrapPreview);
    $("duration-select").addEventListener("change", refreshBootstrapPreview);

    $("btn-compare-alt").addEventListener("click", () => {
      if (!state.alternativePlan) return;
      state.viewingAlt = !state.viewingAlt;
      renderPlanSummary();
      renderForecastChart();
    });

    // Pipeline & Chat triggers
    $("btn-analyze-window").addEventListener("click", () => runPlanningPipeline(false));
    $("btn-quick-plan").addEventListener("click", () => runPlanningPipeline(false));
    $("btn-test-critic-catch").addEventListener("click", () => runPlanningPipeline(true));
    $("btn-run-backtest").addEventListener("click", runBacktest);
    $("btn-refresh-actions").addEventListener("click", refreshProposals);

    $("chat-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const inp = $("chat-input");
      const val = inp.value;
      inp.value = "";
      sendChatQuestion(val);
    });

    const resetChat = () => {
      const box = $("chat-messages");
      const w = $("chat-welcome");
      [...box.children].forEach((c) => { if (c !== w) c.remove(); });
      if (w) w.classList.remove("hidden");
    };
    $("btn-clear-chat").addEventListener("click", resetChat);
    $("btn-pane-clear").addEventListener("click", resetChat);

    $("btn-expand-chat").addEventListener("click", () => {
      state.chatExpanded = !state.chatExpanded;
      document.querySelector(".split-workspace").classList.toggle("chat-expanded", state.chatExpanded);
      $("icon-expand").classList.toggle("hidden", state.chatExpanded);
      $("icon-collapse").classList.toggle("hidden", !state.chatExpanded);
      setTimeout(() => { if (state.forecastChart) state.forecastChart.resize(); }, 80);
    });

    const chartWrap = document.querySelector(".chart-wrap");
    if (window.ResizeObserver && chartWrap) {
      new ResizeObserver(() => { if (state.forecastChart) state.forecastChart.resize(); }).observe(chartWrap);
    }
    window.addEventListener("resize", () => {
      if (state.forecastChart) state.forecastChart.resize();
      if (state.backtestChart) state.backtestChart.resize();
    });

    // Load status, initial live Timestral preview & ClickHouse proposals
    const [stResp] = await Promise.all([fetch("/api/status")]);
    if (stResp.ok) {
      const st = await stResp.json();
      state.status = st;
      const hrs = st.counts?.residual_hourly_data || 0;
      $("health-ch-val").textContent = `${fmtNum(hrs)} hrs`;
      $("health-ml-val").textContent = st.orchestrator_model || "Large 4";
      $("health-lf-val").textContent = st.langfuse_ok ? "Live ON" : "Local";
      $("vibe-model-badge").textContent = st.orchestrator_model || "Large 4";
      $("header-coverage-label").textContent = `${fmtNum(hrs)} hrs · ${(st.coverage?.end_utc || "").slice(0, 10)}`;
      renderWeather(st.weather);
      renderJobBook(st.jobs, st.runbook);
    }

    await Promise.all([refreshBootstrapPreview(), refreshProposals()]);
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
