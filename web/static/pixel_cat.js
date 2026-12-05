/**
 * Authentic Mistral Pixel Cat Sprite & Interactive 4-Station Sunset Guide (V4 Production).
 *
 * Pixel geometry matched directly to Mistral.ai's pixel cat & Mistral Vibe M-Cat mark:
 *  - Crisp White Mistral Cat (#FFFFFF fur, #14151B eyes/nose, #FF5A00 orange collar,
 *    #FFB800 gold bell, flat outstretched front paw, 2-frame wagging tail).
 *  - High-visibility 52px white cat on the vivid 4-band Mistral sunset strip (instant contrast!).
 *  - 66px white hero cat perched on a Mistral gold/orange pixel block inside the always-visible
 *    Chat panel (direct homage to Mistral.ai's homepage hero).
 *  - Fully interactive: click either cat for the live Plain-English Guide + 4-station tour,
 *    or click any station pill along the sunset strip to jump directly to that workflow pillar.
 */

window.PixelCat = (function () {
  // Exact 7x5 Mistral Vibe / Mistral.ai Pixel M-Cat mark
  function renderBrandMCat(container, size = 26, color = "#FF5A00") {
    if (!container) return;
    const h = Math.round((size * 5) / 7);
    container.innerHTML = `
      <svg width="${size}" height="${h}" viewBox="0 0 7 5" shape-rendering="crispEdges" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
        <rect x="1" y="0" width="1" height="1" fill="${color}"/>
        <rect x="5" y="0" width="1" height="1" fill="${color}"/>
        <rect x="1" y="1" width="2" height="1" fill="${color}"/>
        <rect x="4" y="1" width="2" height="1" fill="${color}"/>
        <rect x="1" y="2" width="5" height="1" fill="${color}"/>
        <rect x="1" y="3" width="1" height="1" fill="${color}"/>
        <rect x="3" y="3" width="1" height="1" fill="${color}"/>
        <rect x="5" y="3" width="1" height="1" fill="${color}"/>
        <rect x="0" y="4" width="3" height="1" fill="${color}"/>
        <rect x="4" y="4" width="3" height="1" fill="${color}"/>
      </svg>
    `;
  }

  /**
   * Pixel-accurate Mistral Sitting Cat (13x11 base grid inside 13x15 viewBox).
   * Base orientation faces left (matching Mistral.ai screenshots); set facingRight=true to mirror.
   */
  function buildSittingCatSVG({
    variant = "light", // "light" (crisp white — maximum contrast on obsidian & red sunset) | "dark"
    state = "idle",
    frame = 0,
    facingRight = false,
    walking = false,
    size = 52,
    withPedestal = false,
  } = {}) {
    const fur = variant === "light" ? "#FFFFFF" : "#1E1F28";
    const eye = variant === "light" ? "#14151B" : "#FFFFFF";
    const collar = "#FF5A00";
    const bell = "#FFB800";

    const blink = !walking && (state === "idle" || state === "done") && frame % 11 === 10;
    const tailAlt = frame % 2 === 1;
    const step = walking && frame % 2 === 1;

    const y0 = 4;

    let body = `
      <!-- Row 0: Ear tips -->
      <rect x="2" y="${y0 + 0}" width="1" height="1" fill="${fur}"/>
      <rect x="6" y="${y0 + 0}" width="1" height="1" fill="${fur}"/>
      <!-- Row 1: Inner ears -->
      <rect x="2" y="${y0 + 1}" width="2" height="1" fill="${fur}"/>
      <rect x="5" y="${y0 + 1}" width="2" height="1" fill="${fur}"/>
      <!-- Row 2: Forehead -->
      <rect x="2" y="${y0 + 2}" width="5" height="1" fill="${fur}"/>
      <!-- Row 3: Face + Eyes -->
      <rect x="2" y="${y0 + 3}" width="5" height="1" fill="${fur}"/>
      ${
        blink
          ? ""
          : `<rect x="3" y="${y0 + 3}" width="1" height="1" fill="${eye}"/>
             <rect x="5" y="${y0 + 3}" width="1" height="1" fill="${eye}"/>`
      }
      <!-- Row 4: 1px Snout + Nose + Neck/Back -->
      <rect x="1" y="${y0 + 4}" width="8" height="1" fill="${fur}"/>
      <rect x="4" y="${y0 + 4}" width="1" height="1" fill="${eye}"/>
      <!-- Row 5: Bright Mistral Orange Collar + Upper Back -->
      <rect x="3" y="${y0 + 5}" width="4" height="1" fill="${collar}"/>
      <rect x="7" y="${y0 + 5}" width="2" height="1" fill="${fur}"/>
      <!-- Row 6: Gold Bell + Chest & Back -->
      <rect x="4" y="${y0 + 6}" width="1" height="1" fill="${bell}"/>
      <rect x="5" y="${y0 + 6}" width="5" height="1" fill="${fur}"/>
      <!-- Row 7: Mid Torso -->
      <rect x="4" y="${y0 + 7}" width="6" height="1" fill="${fur}"/>
      <!-- Row 8-9: Lower Seated Body -->
      <rect x="3" y="${y0 + 8}" width="7" height="2" fill="${fur}"/>
    `;

    // Row 10: Signature flat outstretched front paw (or subtle trot step when moving between stations)
    if (walking) {
      body += step
        ? `<rect x="1" y="${y0 + 10}" width="3" height="1" fill="${fur}"/>
           <rect x="7" y="${y0 + 10}" width="3" height="1" fill="${fur}"/>`
        : `<rect x="0" y="${y0 + 10}" width="4" height="1" fill="${fur}"/>
           <rect x="6" y="${y0 + 10}" width="4" height="1" fill="${fur}"/>`;
    } else {
      body += `<rect x="0" y="${y0 + 10}" width="11" height="1" fill="${fur}"/>`;
    }

    // Two authentic Mistral tail frames directly from Mistral.ai
    if (tailAlt) {
      body += `
        <rect x="12" y="${y0 + 6}" width="1" height="1" fill="${fur}"/>
        <rect x="11" y="${y0 + 7}" width="1" height="1" fill="${fur}"/>
        <rect x="10" y="${y0 + 8}" width="2" height="1" fill="${fur}"/>
        <rect x="10" y="${y0 + 9}" width="1" height="1" fill="${fur}"/>
      `;
    } else {
      body += `
        <rect x="11" y="${y0 + 5}" width="1" height="1" fill="${fur}"/>
        <rect x="12" y="${y0 + 6}" width="1" height="2" fill="${fur}"/>
        <rect x="11" y="${y0 + 8}" width="1" height="2" fill="${fur}"/>
      `;
    }

    // Subtle crisp pixel status indicator floating cleanly above the ears
    let badge = "";
    if (state === "clickhouse") {
      badge = `
        <rect x="2" y="1" width="1" height="2" fill="#FAFF69"/>
        <rect x="4" y="0" width="1" height="3" fill="#FAFF69"/>
        <rect x="6" y="1" width="1" height="2" fill="#FAFF69"/>
      `;
    } else if (state === "timestral") {
      const hi = frame % 2 === 0 ? "#FAFF69" : "#FFB800";
      badge = `
        <rect x="4" y="0" width="1" height="3" fill="${hi}"/>
        <rect x="3" y="1" width="3" height="1" fill="${hi}"/>
      `;
    } else if (state === "mistral") {
      const c1 = frame % 3 === 0 ? "#FAFF69" : "#FFFFFF";
      const c2 = frame % 3 === 1 ? "#FAFF69" : "#FFFFFF";
      const c3 = frame % 3 === 2 ? "#FAFF69" : "#FFFFFF";
      badge = `
        <rect x="2" y="1" width="1" height="1" fill="${c1}"/>
        <rect x="4" y="1" width="1" height="1" fill="${c2}"/>
        <rect x="6" y="1" width="1" height="1" fill="${c3}"/>
      `;
    } else if (state === "human_gate") {
      badge = `
        <rect x="4" y="0" width="1" height="2" fill="#FAFF69"/>
        <rect x="4" y="3" width="1" height="1" fill="#FAFF69"/>
      `;
    } else if (state === "celebrate") {
      badge = `
        <rect x="2" y="1" width="1" height="1" fill="#FAFF69"/>
        <rect x="4" y="0" width="1" height="1" fill="#10B981"/>
        <rect x="6" y="1" width="1" height="1" fill="#FAFF69"/>
      `;
    }

    // Optional Mistral.ai signature gold/orange pixel pedestal block beneath the hero cat!
    const totalH = withPedestal ? 18 : 15;
    const pedestal = withPedestal
      ? `
        <rect x="0" y="15" width="13" height="2" fill="#FFB800"/>
        <rect x="0" y="17" width="13" height="1" fill="#FF5A00"/>
      `
      : "";

    const transform = facingRight ? `transform="translate(13, 0) scale(-1, 1)"` : "";
    const height = Math.round((size * totalH) / 13);

    return `
      <svg width="${size}" height="${height}" viewBox="0 0 13 ${totalH}" shape-rendering="crispEdges" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
        <g ${transform}>
          ${badge}
          ${body}
        </g>
        ${pedestal}
      </svg>
    `;
  }

  function renderSittingCat(container, options = {}) {
    if (!container) return;
    container.innerHTML = buildSittingCatSVG(options);
  }

  const STAGE_POSITIONS = {
    idle: 10,
    clickhouse: 12,
    timestral: 37,
    mistral: 61,
    human_gate: 76,
    done: 61,
    celebrate: 90,
  };

  let currentState = "idle";
  let currentPct = STAGE_POSITIONS.idle;
  let facingRight = true;
  let isWalking = false;
  let walkTimeout = null;
  let frame = 0;
  let timer = null;
  let tourTimer = null;
  let onStationSelect = null;
  let onCatClick = null;

  let actorEl, spriteEl, speechEl, gateEl, sparksEl;

  function init(callbacks = {}) {
    onStationSelect = callbacks.onStationSelect || null;
    onCatClick = callbacks.onCatClick || null;

    renderBrandMCat(document.getElementById("brand-logo"), 26, "#FF5A00");

    actorEl = document.getElementById("pixel-cat-actor");
    spriteEl = document.getElementById("cat-sprite");
    speechEl = document.getElementById("cat-speech");
    gateEl = document.getElementById("pixel-gate");
    sparksEl = document.getElementById("cat-sparks");

    if (actorEl) {
      actorEl.addEventListener("click", (e) => {
        e.stopPropagation();
        if (onCatClick) onCatClick();
      });
      actorEl.style.left = `${currentPct}%`;
      actorEl.classList.toggle("speech-left", currentPct >= 50);
    }

    document.querySelectorAll(".track-stations .station").forEach((st) => {
      st.addEventListener("click", () => {
        const stationKey = st.dataset.station;
        if (onStationSelect) onStationSelect(stationKey);
      });
    });

    render();
    if (timer) clearInterval(timer);
    timer = setInterval(() => {
      frame += 1;
      render();
    }, 360);
  }

  function render() {
    if (spriteEl) {
      spriteEl.innerHTML = buildSittingCatSVG({
        variant: "light",
        state: currentState,
        frame,
        facingRight,
        walking: isWalking,
        size: 52,
      });
    }
    const wCat = document.getElementById("welcome-cat");
    if (wCat) {
      wCat.innerHTML = buildSittingCatSVG({
        variant: "light",
        state: currentState,
        frame,
        facingRight: false,
        walking: false,
        size: 66,
        withPedestal: true,
      });
    }
    const popCat = document.getElementById("cat-popover-avatar");
    if (popCat) {
      popCat.innerHTML = buildSittingCatSVG({
        variant: "light",
        state: currentState,
        frame,
        facingRight: false,
        walking: false,
        size: 42,
      });
    }
  }

  function highlightStation(stage) {
    const activeKey = stage === "celebrate" ? "human_gate" : stage === "done" ? "mistral" : stage;
    document.querySelectorAll(".track-stations .station").forEach((el) => {
      el.classList.toggle("active", el.dataset.station === activeKey);
    });
  }

  function setStage(stage, label) {
    const nextState = STAGE_POSITIONS[stage] !== undefined ? stage : "idle";
    const nextPct = STAGE_POSITIONS[nextState];
    const moved = Math.abs(nextPct - currentPct) > 0.5;

    if (moved) {
      facingRight = nextPct > currentPct;
      isWalking = true;
      if (walkTimeout) clearTimeout(walkTimeout);
      walkTimeout = setTimeout(() => {
        isWalking = false;
        facingRight = currentState === "human_gate";
        render();
      }, 720);
    }

    currentState = nextState;
    currentPct = nextPct;

    if (actorEl) {
      actorEl.dataset.state = currentState;
      actorEl.style.left = `${currentPct}%`;
      actorEl.classList.toggle("speech-left", currentPct >= 50);
    }
    if (speechEl && label) {
      speechEl.textContent = label;
    }
    if (gateEl) {
      gateEl.dataset.open = currentState === "celebrate" ? "true" : "false";
    }

    highlightStation(currentState);
    render();
  }

  function celebrate(label = "Approved — battery plan executed & logged") {
    setStage("celebrate", label);
    if (sparksEl) {
      sparksEl.innerHTML = "";
      const colors = ["#FAFF69", "#FFB800", "#FFFFFF", "#10B981"];
      for (let i = 0; i < 12; i++) {
        const s = document.createElement("div");
        s.className = "spark";
        const angle = (Math.PI * 2 * i) / 12;
        const dist = 18 + Math.random() * 26;
        s.style.background = colors[i % colors.length];
        s.style.setProperty("--dx", `${Math.round(Math.cos(angle) * dist)}px`);
        s.style.setProperty("--dy", `${Math.round(Math.sin(angle) * dist - 14)}px`);
        sparksEl.appendChild(s);
      }
      setTimeout(() => {
        if (sparksEl) sparksEl.innerHTML = "";
      }, 950);
    }
  }

  function runGuidedTour(steps = [], onStep = null, onDone = null) {
    if (tourTimer) clearTimeout(tourTimer);
    let idx = 0;
    function next() {
      if (idx >= steps.length) {
        if (onDone) onDone();
        return;
      }
      const step = steps[idx++];
      setStage(step.stage, step.label);
      if (onStep) onStep(step, idx - 1);
      tourTimer = setTimeout(next, step.delay || 2200);
    }
    next();
  }

  function stopTour() {
    if (tourTimer) {
      clearTimeout(tourTimer);
      tourTimer = null;
    }
  }

  return {
    init,
    setStage,
    celebrate,
    renderBrandMCat,
    renderSittingCat,
    buildSittingCatSVG,
    runGuidedTour,
    stopTour,
    getState: () => currentState,
  };
})();
