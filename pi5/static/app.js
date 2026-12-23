(() => {
  const wsProto = location.protocol === "https:" ? "wss:" : "ws:";
  let ws = null;

  const state = {
    mode: "MANUAL",
    estopLatched: false,
    watchdogHalted: false,
    throttle: 0,
    yaw_rate: 0,
    conveyor: 0,
    conveyorSpeed: Math.max(20, Math.min(100, Number(localStorage.getItem("boat.conveyorSpeed")) || 85)),
    domain: "LAKE",
    scenario: "TRASH",
    recording: false,
    controlType: localStorage.getItem("boat.controlType") || "single",
    videoFit: localStorage.getItem("boat.videoFit") || "cover",
    themeVariant: localStorage.getItem("boat.themeVariant") || "light",
    pendingDeleteClipId: null,
  };

  // HUD & Controls Refs
  const videoFeed = document.getElementById("video-feed");
  const statePill = document.getElementById("state-pill");
  const ev3Badge = document.getElementById("ev3-link-badge");
  const aiBadge = document.getElementById("ai-badge");
  const camFaultBadge = document.getElementById("cam-fault-badge");
  const recBadge = document.getElementById("rec-badge");
  const valBatt = document.getElementById("val-batt");
  const valGyro = document.getElementById("val-gyro");
  const valPing = document.getElementById("val-ping");
  const hudEnv = document.getElementById("hud-env");
  const hudLrpm = document.getElementById("hud-lrpm");
  const hudRrpm = document.getElementById("hud-rrpm");
  const hudCrpm = document.getElementById("hud-crpm");
  const valThrottle = document.getElementById("val-throttle");
  const valYaw = document.getElementById("val-yaw");
  const convSpeedSlider = document.getElementById("conv-speed-slider");
  const valConvSpeed = document.getElementById("val-conv-speed");

  const btnQuickRec = document.getElementById("btn-quick-rec");
  const btnEstop = document.getElementById("btn-estop");
  const btnResetEstop = document.getElementById("btn-reset-estop");
  const btnZeroGyro = document.getElementById("btn-zero-gyro");
  const btnRecToggle = document.getElementById("btn-rec-toggle");
  const recCounter = document.getElementById("rec-counter");
  const recWarning = document.getElementById("rec-warning");
  const camSourceInfo = document.getElementById("cam-source-info");
  const diskFree = document.getElementById("disk-free");
  const clipsList = document.getElementById("clips-list");
  let lastCamFaultKey = "";
  let lastCamSourceText = "";

  const joystickLeftWrap = document.getElementById("joystick-left-wrap");
  const joystickLeft = document.getElementById("joystick-left");
  const joystickLeftKnob = document.getElementById("joystick-left-knob");
  const leftStickTag = document.getElementById("left-stick-tag");

  const joystickRightWrap = document.getElementById("joystick-right-wrap");
  const joystickRight = document.getElementById("joystick-right");
  const joystickRightKnob = document.getElementById("joystick-right-knob");
  const wasdPad = document.getElementById("wasd-pad");

  // Settings Drawer & Delete Modal Refs
  const drawer = document.getElementById("settings-drawer");
  const drawerOpenBtn = document.getElementById("drawer-open");
  const drawerCloseBtn = document.getElementById("drawer-close");
  const scroller = drawer.querySelector(".Drawer-scroller");
  const sheet = drawer.querySelector(".Drawer-sheet");
  const deleteDialog = document.getElementById("delete-dialog");
  const deleteDialogBody = document.getElementById("delete-dialog-body");

  function sendWs(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(obj));
    }
  }

  function connectWs() {
    ws = new WebSocket(`${wsProto}//${location.host}/ws/control`);
    ws.addEventListener("open", () => {
      sendWs({ conveyor_speed: Number((state.conveyorSpeed / 100).toFixed(2)) });
    });
    ws.addEventListener("message", (evt) => {
      const msg = JSON.parse(evt.data);
      if (msg.type === "pong" && msg.client_ts) {
        const rtt = Math.max(1, Math.round(performance.now() - msg.client_ts));
        valPing.textContent = `${rtt}ms`;
      } else if (msg.type === "telemetry") {
        renderTelemetry(msg.payload);
      }
    });
    ws.addEventListener("close", () => {
      valPing.textContent = "--ms";
      setTimeout(connectWs, 1000);
    });
  }

  function renderTelemetry(t) {
    state.estopLatched = Boolean(t.estop_latched);
    state.watchdogHalted = Boolean(t.watchdog_halted);
    state.mode = t.mode || (t.state === "AUTO" ? "AUTO" : "MANUAL");
    const isAuto = state.mode === "AUTO" && !state.estopLatched && !state.watchdogHalted;

    statePill.textContent = t.state;
    statePill.className = "pill pill-btn " + (
      state.estopLatched
        ? "pill-estop"
        : (state.watchdogHalted ? "pill-halt" : (isAuto ? "pill-auto" : "pill-manual"))
    );
    statePill.disabled = state.estopLatched || state.watchdogHalted;
    statePill.setAttribute("aria-pressed", String(isAuto));
    statePill.title = state.estopLatched
      ? "Reset E-STOP before changing mode"
      : (isAuto
        ? "AUTO (AI) active \u2014 click to return to MANUAL"
        : "MANUAL active \u2014 click to switch to AUTO (AI)");

    const ai = t.ai || {};
    document.getElementById("ai-home").hidden = !ai.deployment || !isAuto;
    document.getElementById("ai-empty").hidden = !ai.deployment || isAuto;
    document.getElementById("ai-info").textContent = ai.deployment ?
      [ai.deployment,ai.vision_error || ai.status_text,ai.item_count+" items",
       ai.fill_pct+"% full",ai.loop_hz+" Hz"].join(" · ") : "";
    if (isAuto) {
      aiBadge.hidden = false;
      aiBadge.textContent = ai.model_loaded
        ? `AI: ${ai.fsm_state || "ACTIVE"}`
        : `AI: ${ai.fsm_state || "STANDBY"} \u2022 ${ai.status_text || "Awaiting AI model"}`;
    } else if (ai.error) {
      aiBadge.hidden = false;
      aiBadge.textContent = ai.error;
    } else {
      aiBadge.hidden = true;
    }

    if (isAuto && t.cmd) {
      valThrottle.textContent = Number(t.cmd.throttle || 0).toFixed(2);
      valYaw.textContent = Number(t.cmd.yaw_rate || 0).toFixed(2);
      setActiveInGroup("data-conv", Number(t.cmd.conveyor || 0));
      if (typeof t.cmd.conveyor_speed === "number") {
        syncConveyorSlider(Math.round(t.cmd.conveyor_speed * 100), false);
      }
    }

    btnResetEstop.hidden = !state.estopLatched;
    btnEstop.hidden = state.estopLatched;

    const ev3 = t.ev3 || {};
    valBatt.textContent = `${Number(ev3.battery_v || 0).toFixed(2)}V`;
    valGyro.textContent = `${Math.round(Number(ev3.gyro_yaw_deg || 0))}\u00B0`;
    hudLrpm.textContent = Math.round(Number(ev3.left_rpm || 0));
    hudRrpm.textContent = Math.round(Number(ev3.right_rpm || 0));
    hudCrpm.textContent = Math.round(Number(ev3.conveyor_rpm || 0));

    ev3Badge.textContent = ev3.ev3_link_ok ? "EV3 LINKED" : "EV3 WAIT";
    ev3Badge.className = `badge ${ev3.ev3_link_ok ? "badge-ok" : "badge-warn"}`;
    hudEnv.textContent = `${state.domain} \u2022 ${state.scenario}`;

    if (t.disk) {
      diskFree.textContent = `${t.disk.free_gb} GB free`;
    }

    const rec = t.recorder || {};
    state.recording = Boolean(rec.recording);
    if (state.recording) {
      const secs = Math.floor(rec.elapsed_s || 0);
      const mm = String(Math.floor(secs / 60)).padStart(2, "0");
      const ss = String(secs % 60).padStart(2, "0");
      recBadge.hidden = false;
      recBadge.textContent = `REC ${mm}:${ss} \u2022 ${rec.frame_count}f`;
      recCounter.textContent = `Recording: ${rec.frame_count}f`;
      btnRecToggle.textContent = "STOP REC";
      btnRecToggle.className = "btn-rec-stop";
      btnQuickRec.classList.add("recording");
      btnQuickRec.textContent = "STOP";
    } else {
      recBadge.hidden = true;
      recCounter.textContent = "Ready";
      btnRecToggle.textContent = "START REC";
      btnRecToggle.className = "btn-rec-start";
      btnQuickRec.classList.remove("recording");
      btnQuickRec.textContent = "REC";
    }

    if (rec.warning) {
      recWarning.hidden = false;
      recWarning.textContent = rec.warning;
    } else {
      recWarning.hidden = true;
    }

    const cam = t.camera || {};
    const frameAge = Number(t.frame_age_s ?? 999);
    const camModel = String(cam.model || "imx500").toUpperCase();
    const camMode = cam.rpk_loaded ? (cam.rpk_name || "RPK") : "Raw RGB";
    const camRot = Number(cam.rotation || 0);
    const camRotLabel = camRot !== 0 ? ` \u2022 ${camRot}\u00B0` : "";
    const camStatus = cam.error ? "FAULT" : (cam.ready && frameAge <= 1.0 ? "LIVE" : "WAIT");
    const sourceText = `Pi AI Camera (${camModel}) \u2022 ${camMode}${camRotLabel} \u2022 ${camStatus}`;
    if (camSourceInfo && sourceText !== lastCamSourceText) {
      lastCamSourceText = sourceText;
      camSourceInfo.textContent = sourceText;
    }

    const showCamFault = Boolean(cam.error) || frameAge > 1.0;
    const faultText = cam.error ? "CAM FAULT" : "CAM WAIT";
    const faultClass = cam.error ? "badge badge-rec" : "badge badge-warn";
    const faultKey = `${showCamFault}|${faultText}|${faultClass}`;
    if (camFaultBadge && faultKey !== lastCamFaultKey) {
      lastCamFaultKey = faultKey;
      camFaultBadge.hidden = !showCamFault;
      if (showCamFault) {
        camFaultBadge.textContent = faultText;
        camFaultBadge.className = faultClass;
      }
    }
  }

  // Reusable Pointer-Events Game Joystick (supports "both", "throttle", "yaw")
  function pushDrive(throttle, yaw, isUserInput = true) {
    state.throttle = throttle;
    state.yaw_rate = yaw;
    valThrottle.textContent = throttle.toFixed(2);
    valYaw.textContent = yaw.toFixed(2);
    const payload = { throttle, yaw_rate: yaw };
    if (isUserInput && state.mode === "AUTO" && (Math.abs(throttle) > 0.01 || Math.abs(yaw) > 0.01)) {
      payload.mode = "MANUAL";
    }
    sendWs(payload);
  }

  function bindJoystick(zoneEl, knobEl, getAxisMode) {
    let pointerId = null;

    function maxRadius() {
      return Math.max(36, zoneEl.clientWidth * 0.34);
    }

    function moveKnob(normX, normY) {
      const r = maxRadius();
      knobEl.style.transform = `translate(${normX * r}px, ${-normY * r}px)`;
    }

    function updateFromClient(clientX, clientY) {
      const rect = zoneEl.getBoundingClientRect();
      const r = maxRadius();
      const mode = getAxisMode();
      let dx = mode === "throttle" ? 0 : clientX - (rect.left + rect.width / 2);
      let dy = mode === "yaw" ? 0 : clientY - (rect.top + rect.height / 2);
      const dist = Math.hypot(dx, dy);
      if (dist > r) {
        dx = (dx / dist) * r;
        dy = (dy / dist) * r;
      }

      let nx = dx / r;
      let ny = -dy / r;
      if (Math.abs(nx) < 0.06) nx = 0;
      if (Math.abs(ny) < 0.06) ny = 0;

      let nextThrottle = state.throttle;
      let nextYaw = state.yaw_rate;
      if (mode === "throttle") {
        nx = 0;
        nextThrottle = Number(ny.toFixed(2));
        moveKnob(0, ny);
      } else if (mode === "yaw") {
        ny = 0;
        nextYaw = Number(nx.toFixed(2));
        moveKnob(nx, 0);
      } else {
        nextThrottle = Number(ny.toFixed(2));
        nextYaw = Number(nx.toFixed(2));
        moveKnob(nx, ny);
      }

      if (nextThrottle !== state.throttle || nextYaw !== state.yaw_rate || state.mode === "AUTO") {
        pushDrive(nextThrottle, nextYaw);
      }
    }

    function release(e) {
      if (pointerId !== null && (!e || e.pointerId === pointerId)) {
        pointerId = null;
        moveKnob(0, 0);
        const mode = getAxisMode();
        if (mode === "throttle") pushDrive(0, state.yaw_rate);
        else if (mode === "yaw") pushDrive(state.throttle, 0);
        else pushDrive(0, 0);
      }
    }

    zoneEl.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      pointerId = e.pointerId;
      zoneEl.setPointerCapture(e.pointerId);
      updateFromClient(e.clientX, e.clientY);
    });
    zoneEl.addEventListener("pointermove", (e) => {
      if (pointerId === e.pointerId) updateFromClient(e.clientX, e.clientY);
    });
    zoneEl.addEventListener("pointerup", release);
    zoneEl.addEventListener("pointercancel", release);
    zoneEl.addEventListener("lostpointercapture", release);

    return { moveKnob, release };
  }

  const leftStick = bindJoystick(
    joystickLeft,
    joystickLeftKnob,
    () => (state.controlType === "dual" ? "throttle" : "both")
  );
  const rightStick = bindJoystick(joystickRight, joystickRightKnob, () => "yaw");

  // Control Type Switcher (Single Stick | Dual FPV | Laptop WASD)
  function setActiveInGroup(attr, value) {
    document.querySelectorAll(`[${attr}]`).forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute(attr) === String(value));
    });
  }

  function applyControlType(type) {
    state.controlType = ["single", "dual", "wasd"].includes(type) ? type : "single";
    localStorage.setItem("boat.controlType", state.controlType);
    setActiveInGroup("data-ctrl-type", state.controlType);

    joystickLeftWrap.hidden = state.controlType === "wasd";
    joystickRightWrap.hidden = state.controlType !== "dual";
    wasdPad.hidden = state.controlType !== "wasd";
    leftStickTag.textContent = state.controlType === "dual" ? "THROTTLE" : "DRIVE";
    pushDrive(0, 0, false);
    leftStick.moveKnob(0, 0);
    rightStick.moveKnob(0, 0);
  }

  function applyVideoFit(fit) {
    state.videoFit = fit === "contain" ? "contain" : "cover";
    localStorage.setItem("boat.videoFit", state.videoFit);
    setActiveInGroup("data-video-fit", state.videoFit);
    videoFeed.classList.toggle("fit-contain", state.videoFit === "contain");
  }

  function applyThemeVariant(variant) {
    state.themeVariant = variant === "dark" ? "dark" : "light";
    localStorage.setItem("boat.themeVariant", state.themeVariant);
    setActiveInGroup("data-theme-variant", state.themeVariant);
    if (state.themeVariant === "light") {
      document.documentElement.removeAttribute("data-theme");
    } else {
      document.documentElement.setAttribute("data-theme", state.themeVariant);
    }
  }

  document.querySelectorAll("[data-ctrl-type]").forEach((btn) => {
    btn.addEventListener("click", () => applyControlType(btn.getAttribute("data-ctrl-type")));
  });

  document.querySelectorAll("[data-video-fit]").forEach((btn) => {
    btn.addEventListener("click", () => applyVideoFit(btn.getAttribute("data-video-fit")));
  });

  document.querySelectorAll("[data-theme-variant]").forEach((btn) => {
    btn.addEventListener("click", () => applyThemeVariant(btn.getAttribute("data-theme-variant")));
  });

  // Laptop Keyboard + Clickable WASD Pad
  const pressedKeys = new Set();
  function syncKeyboardDrive(isUserInput = true) {
    let t = 0;
    let y = 0;
    if (pressedKeys.has("w") || pressedKeys.has("arrowup")) t += 1.0;
    if (pressedKeys.has("s") || pressedKeys.has("arrowdown")) t -= 1.0;
    if (pressedKeys.has("d") || pressedKeys.has("arrowright")) y += 1.0;
    if (pressedKeys.has("a") || pressedKeys.has("arrowleft")) y -= 1.0;

    document.querySelectorAll(".keycap[data-key]").forEach((el) => {
      const k = el.getAttribute("data-key");
      el.classList.toggle("pressed", pressedKeys.has(k));
    });

    if (state.controlType === "dual") {
      leftStick.moveKnob(0, t);
      rightStick.moveKnob(y, 0);
    } else if (state.controlType === "single") {
      leftStick.moveKnob(y, t);
    }
    pushDrive(Number(t.toFixed(2)), Number(y.toFixed(2)), isUserInput);
  }

  document.querySelectorAll(".keycap[data-key]").forEach((btn) => {
    const k = btn.getAttribute("data-key");
    btn.addEventListener("pointerdown", () => {
      pressedKeys.add(k);
      syncKeyboardDrive();
    });
    const up = () => {
      if (pressedKeys.delete(k)) syncKeyboardDrive();
    };
    btn.addEventListener("pointerup", up);
    btn.addEventListener("pointercancel", up);
    btn.addEventListener("pointerleave", up);
  });

  window.addEventListener("keydown", (e) => {
    if (drawer.open || deleteDialog.open) return;
    const k = e.key.toLowerCase();
    if (k === " ") {
      e.preventDefault();
      sendWs({ action: "estop" });
      return;
    }
    if (e.target && e.target.tagName === "INPUT" && k.startsWith("arrow")) {
      return;
    }
    if (["w", "a", "s", "d", "arrowup", "arrowdown", "arrowleft", "arrowright"].includes(k)) {
      e.preventDefault();
      if (!pressedKeys.has(k)) {
        pressedKeys.add(k);
        syncKeyboardDrive();
      }
    }
  });

  window.addEventListener("keyup", (e) => {
    const k = e.key.toLowerCase();
    if (pressedKeys.delete(k)) {
      syncKeyboardDrive();
    }
  });

  window.addEventListener("blur", () => {
    pressedKeys.clear();
    leftStick.release(null);
    rightStick.release(null);
    syncKeyboardDrive(false);
  });

  // Mode Toggle (MANUAL <-> AUTO AI)
  statePill.addEventListener("click", () => {
    if (state.estopLatched || state.watchdogHalted) return;
    const nextMode = state.mode === "AUTO" ? "MANUAL" : "AUTO";
    if (nextMode === "AUTO") {
      pressedKeys.clear();
      leftStick.moveKnob(0, 0);
      rightStick.moveKnob(0, 0);
      state.throttle = 0;
      state.yaw_rate = 0;
    }
    sendWs({ mode: nextMode });
  });

  // Conveyor Speed Slider (20%..100%)
  function syncConveyorSlider(pct, send = false) {
    const clamped = Math.max(20, Math.min(100, Math.round(Number(pct) || 85)));
    state.conveyorSpeed = clamped;
    localStorage.setItem("boat.conveyorSpeed", String(clamped));
    if (convSpeedSlider) {
      convSpeedSlider.value = String(clamped);
      convSpeedSlider.setAttribute("aria-valuetext", `${clamped}%`);
      convSpeedSlider.style.setProperty("--attr-min", convSpeedSlider.min || "20");
      convSpeedSlider.style.setProperty("--attr-max", convSpeedSlider.max || "100");
      convSpeedSlider.style.setProperty("--control-value", String(clamped));
    }
    if (valConvSpeed) {
      valConvSpeed.textContent = `${clamped}%`;
    }
    if (send) {
      const payload = { conveyor_speed: Number((clamped / 100).toFixed(2)) };
      if (state.mode === "AUTO") payload.mode = "MANUAL";
      sendWs(payload);
    }
  }

  if (convSpeedSlider) {
    convSpeedSlider.addEventListener("input", () => {
      syncConveyorSlider(Number(convSpeedSlider.value), true);
    });
  }

  // Segmented Hardware Controls (Conveyor, Domain, Scenario)
  document.querySelectorAll("[data-conv]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const val = Number(btn.getAttribute("data-conv"));
      state.conveyor = val;
      setActiveInGroup("data-conv", val);
      const payload = {
        conveyor: val,
        conveyor_speed: Number((state.conveyorSpeed / 100).toFixed(2)),
      };
      if (state.mode === "AUTO") payload.mode = "MANUAL";
      sendWs(payload);
    });
  });

  document.querySelectorAll("[data-domain]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.domain = btn.getAttribute("data-domain");
      setActiveInGroup("data-domain", state.domain);
      hudEnv.textContent = `${state.domain} \u2022 ${state.scenario}`;
    });
  });

  document.querySelectorAll("[data-scenario]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.scenario = btn.getAttribute("data-scenario");
      setActiveInGroup("data-scenario", state.scenario);
      hudEnv.textContent = `${state.domain} \u2022 ${state.scenario}`;
    });
  });

  btnEstop.addEventListener("click", () => {
    pressedKeys.clear();
    pushDrive(0, 0, false);
    setActiveInGroup("data-conv", 0);
    sendWs({ action: "estop" });
  });

  btnResetEstop.addEventListener("click", () => sendWs({ action: "reset_estop" }));
  document.getElementById("ai-home").onclick = () => sendWs({action:"return_home"});
  document.getElementById("ai-empty").onclick = () => {
    if (confirm("Basket physically empty?")) sendWs({action:"empty_bin"});
  };
  btnZeroGyro.addEventListener("click", () => sendWs({ action: "zero_gyro" }));

  // Top-Right Slide-Over Settings Drawer (Modern Web Guidance scroll-snap + IntersectionObserver)
  let sheetWasVisible = false;

  async function openDrawer() {
    sheetWasVisible = false;
    drawer.showModal();
    if (!CSS.supports("scroll-initial-target", "nearest")) {
      scroller.scrollTo({ left: 0, behavior: "instant" });
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    }
    scroller.scrollTo({ left: scroller.scrollWidth, behavior: "auto" });
  }

  function closeDrawer() {
    scroller.scrollTo({ left: 0, behavior: "auto" });
  }

  function onDrawerOpened() {
    drawerOpenBtn.setAttribute("aria-expanded", "true");
    refreshClips();
  }

  function onDrawerClosed() {
    if (drawer.open) drawer.close();
    drawerOpenBtn.setAttribute("aria-expanded", "false");
    sheetWasVisible = false;
  }

  if (!CSS.supports("animation-timeline: scroll()")) {
    scroller.addEventListener("scroll", () => {
      const maxScroll = Math.max(1, sheet.offsetWidth);
      const ratio = Math.max(0, Math.min(1, scroller.scrollLeft / maxScroll));
      drawer.style.setProperty("--drawer-backdrop", ratio);
    });
  }

  const visibleThreshold = 1 / Math.max(320, window.innerWidth);
  const observer = new IntersectionObserver(
    (entries) => {
      const entry = entries.at(-1);
      if (!entry || !drawer.open) return;
      if (entry.intersectionRatio >= 0.15) {
        sheetWasVisible = true;
      }
      if (entry.intersectionRatio >= 0.95) {
        onDrawerOpened();
      } else if (sheetWasVisible && entry.intersectionRatio < visibleThreshold) {
        onDrawerClosed();
      }
    },
    { root: drawer, threshold: [visibleThreshold, 0.15, 0.95] }
  );
  observer.observe(sheet);

  drawerOpenBtn.addEventListener("click", openDrawer);
  drawerCloseBtn.addEventListener("click", closeDrawer);
  drawer.addEventListener("click", (event) => {
    if (!sheet.contains(event.target)) closeDrawer();
  });
  drawer.addEventListener("cancel", (event) => {
    if (event.cancelable) {
      event.preventDefault();
      closeDrawer();
    }
  });

  // Recorder & Clips API
  async function toggleRecording() {
    if (!state.recording) {
      const res = await fetch("/api/clips/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ domain: state.domain, scenario: state.scenario }),
      });
      if (!res.ok) {
        const err = await res.json();
        recWarning.hidden = false;
        recWarning.textContent = err.detail || "Failed to start recording.";
      }
    } else {
      await fetch("/api/clips/stop", { method: "POST" });
      await refreshClips();
    }
  }

  btnRecToggle.addEventListener("click", toggleRecording);
  btnQuickRec.addEventListener("click", toggleRecording);

  async function refreshClips() {
    try {
      const res = await fetch("/api/clips");
      const data = await res.json();
      if (data.disk) {
        diskFree.textContent = `${data.disk.free_gb} GB free`;
      }
      renderClipsList(data.clips || []);
    } catch {
      // Ignore transient poll errors
    }
  }

  function renderClipsList(clips) {
    clipsList.replaceChildren();
    if (!clips.length) {
      const p = document.createElement("p");
      p.className = "empty-msg";
      p.textContent = "No clips recorded yet.";
      clipsList.appendChild(p);
      return;
    }

    for (const clip of clips) {
      const row = document.createElement("div");
      row.className = "clip-row";

      const info = document.createElement("div");
      info.className = "clip-info";

      const title = document.createElement("span");
      title.className = "clip-title";
      title.textContent = clip.clip_id;

      const meta = document.createElement("span");
      meta.className = "clip-meta";
      meta.textContent = `${clip.domain} / ${clip.scenario} \u2022 ${clip.frame_count} frames \u2022 ${clip.size_mb} MB`;

      info.append(title, meta);

      const actions = document.createElement("div");
      actions.className = "clip-actions";

      const dlLink = document.createElement("a");
      dlLink.className = "btn-link";
      dlLink.href = `/api/clips/${encodeURIComponent(clip.clip_id)}/download`;
      dlLink.textContent = "ZIP";

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn-danger";
      delBtn.textContent = "Delete";
      delBtn.disabled = Boolean(clip.active);
      delBtn.addEventListener("click", () => {
        state.pendingDeleteClipId = clip.clip_id;
        deleteDialogBody.textContent = `Delete "${clip.clip_id}" (${clip.frame_count} frames, ${clip.size_mb} MB)? Make sure you saved the ZIP first.`;
        deleteDialog.showModal();
      });

      actions.append(dlLink, delBtn);
      row.append(info, actions);
      clipsList.appendChild(row);
    }
  }

  deleteDialog.addEventListener("close", async () => {
    const choice = deleteDialog.returnValue;
    deleteDialog.returnValue = "";
    const targetId = state.pendingDeleteClipId;
    state.pendingDeleteClipId = null;

    if (choice === "delete" && targetId) {
      await fetch(`/api/clips/${encodeURIComponent(targetId)}`, { method: "DELETE" });
      await refreshClips();
    }
  });

  // Init saved preferences & 200 ms heartbeat
  applyControlType(state.controlType);
  applyVideoFit(state.videoFit);
  applyThemeVariant(state.themeVariant);
  syncConveyorSlider(state.conveyorSpeed, false);

  setInterval(() => {
    sendWs({ type: "ping", client_ts: performance.now() });
  }, 200);

  connectWs();
  refreshClips();
  setInterval(refreshClips, 4000);
})();
