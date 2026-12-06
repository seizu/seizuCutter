// Phone page of the remote control (spec section 6, layout A).
// Flow: on load claim (take the slot, returns the session id), then state every 0.5 s with the
// header X-Seizu-Session. Polling also holds the slot (30 s rule).
// Server answers: 401 not connected (silently claim again), 404 wrong key or server gone
// ("Remote control ended.", polling ends), 409 taken, 410 disconnected on the PC (no new login, polling
// ends), network error: bar "Connection to SeizuCutter lost", polling continues.
// One tap sends exactly one command. Until the answer arrives the buttons are locked (emergency stop excepted).
// Locks as on the PC via locks.js, texts in the language of the PC UI (state.language).
// All addresses are relative, the page lives below /r/<key>/.
(function () {
  "use strict";

  const POLL_MS = 500;
  const RETRY_MS = 1000;
  const POLL_TIMEOUT_MS = 5000;
  const INFO_MS = 4000;
  const CONFIRM_DELAY_MS = 800;   // Warning dialog: "Cutter is removed" is locked this long
  const STOP_TIMEOUT_MS = 3000;   // Emergency stop: time limit per request, tappable again right afterwards
  const COMMAND_TIMEOUT_MS = 15000;   // Commands: generous limit, except job start (no limit)
  const SESSION_HEADER = "X-Seizu-Session";
  // One step size for X, Y and Z (30.11.2026).
  const STEPS = [10, 1, 0.1, 0.05];
  // In these steps "Done" and "Cancel" are in the box "Move", the assistant only shows the text.
  const JOG_STEPS = ["z.jog_to_contact", "offset.jog_to_mark", "limits.front_left", "limits.back_right"];

  const FLOWS = {
    home: tk("cal.flow_home"),
    z: tk("cal.flow_z"),
    cross: tk("cal.flow_cross"),
    offset: tk("cal.flow_offset"),
    limits: tk("cal.flow_limits"),
  };

  // Button per step and action, like calibration.js on the PC. checks: cut the cross with the safety notice.
  const ACTIONS = {
    "home.remove_cutter": { confirm: { method: "home_confirm_removed", label: tk("cal.confirm_removed") } },
    "home.confirm_still": { confirm: { method: "home_confirm_still", label: tk("cal.confirm_still") } },
    "z.mount_cutter": { confirm: { method: "cal_z_confirm", label: tk("cal.confirm_mounted") } },
    "z.place_material": { confirm: { method: "cal_z_confirm", label: tk("cal.confirm_material") } },
    "z.jog_to_contact": { finish: { method: "cal_z_finish", label: tk("cal.finish") } },
    "cross.mount_cutter": { confirm: { method: "cal_cross_ready", label: tk("cal.confirm_mounted") } },
    "cross.place_material": { confirm: { method: "cal_cross_ready", label: tk("cal.confirm_material") } },
    "cross.confirm_cut": { confirm: { method: "cal_cross_confirm", label: tk("cal.cut_cross"), checks: true } },
    "offset.remove_cutter": { confirm: { method: "cal_offset_confirm_removed", label: tk("cal.confirm_removed") } },
    "offset.jog_to_mark": { finish: { method: "cal_offset_finish", label: tk("cal.finish") } },
    "limits.front_left": { finish: { method: "cal_limits_take", label: tk("cal.limits_take_front_left") } },
    "limits.back_right": { finish: { method: "cal_limits_take", label: tk("cal.limits_take_back_right") } },
  };

  // After cancelling in these steps the hint stays until it is tapped away.
  const CANCEL_HINTS = {
    "offset.remove_cutter": tk("offset.canceled"),
    "offset.jog_to_mark": tk("offset.canceled"),
    "limits.front_left": tk("limits.canceled"),
    "limits.back_right": tk("limits.canceled"),
  };

  const app = {
    sid: null,          // session id from claim
    state: null,        // last state (remote_state)
    ended: null,        // null, "busy", "ended" or "kicked"
    lost: false,        // the last request failed in the network
    busy: false,        // a command is running, buttons locked
    epoch: 0,           // counts finished commands, older polls are discarded
    timer: null,
    polling: false,
    claiming: null,
    step: 1,           // step size for X, Y and Z
    dialog: null,       // closes the open dialog with null
  };
  const ui = {};

  // Helpers

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else node.setAttribute(k, v);
    }
    node.append(...children);
    return node;
  }

  function fmt(value, digits) {
    return value === null || value === undefined ? "-" : Number(value).toFixed(digits);
  }

  // Text for a key. If the language file does not know it (for example remote.too_large), error.internal applies.
  function text(key, params) {
    const value = t(key, params);
    return value === key ? t("error.internal") : value;
  }

  function keyError(key) {
    const err = new Error(key);
    err.key = key;
    return err;
  }

  // Error without a message: the page already shows a final state.
  function silentError() {
    const err = new Error("silent");
    err.silent = true;
    return err;
  }

  function isDone(step) {
    return !!step && step.actions.length === 1 && step.actions[0] === "done";
  }

  function isStep(data) {
    return !!data && typeof data.key === "string" && Array.isArray(data.actions);
  }

  function flowOf(key) {
    const prefix = String(key).split(".")[0];
    return prefix in FLOWS ? prefix : null;
  }

  // Connection to the server

  // One request. Returns {status, result}, status 0 on a network error or timeout.
  async function request(name, body, timeoutMs) {
    const headers = { "Content-Type": "application/json" };
    if (name !== "claim" && app.sid) headers[SESSION_HEADER] = app.sid;
    const controller = timeoutMs ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    try {
      const response = await fetch("api/" + name, {
        method: "POST",
        headers,
        body: JSON.stringify(body || {}),
        cache: "no-store",
        signal: controller ? controller.signal : undefined,
      });
      let result = null;
      try {
        result = await response.json();
      } catch (err) {
        result = null;
      }
      return { status: response.status, result };
    } catch (err) {
      return { status: 0, result: null };
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  // Take the slot. true: id there. On 409, 404 the page ends, on a network error the bar appears.
  function claim() {
    if (app.claiming) return app.claiming;
    app.claiming = (async () => {
      const { status, result } = await request("claim", {}, POLL_TIMEOUT_MS);
      if (app.ended) return false;
      if (status === 0) {
        setLost(true);
        return false;
      }
      setLost(false);
      if (status === 200 && result && result.ok && result.data && result.data.session) {
        app.sid = result.data.session;
        return true;
      }
      if (status === 409) end("busy");
      else if (status === 404) end("ended");
      else if (status === 410) end("kicked");
      return false;
    })();
    return app.claiming.finally(() => { app.claiming = null; });
  }

  function schedule(ms) {
    if (app.ended || app.timer !== null) return;
    app.timer = setTimeout(poll, ms);
  }

  // Poll again at once (after a command). If a poll is running, it is discarded and repeated right away.
  function refreshNow() {
    if (app.timer !== null && !app.polling) {
      clearTimeout(app.timer);
      app.timer = null;
      poll();
    }
  }

  async function poll() {
    app.timer = null;
    if (app.ended || app.polling) return;
    app.polling = true;
    let next = POLL_MS;
    try {
      if (!app.sid && !(await claim())) {
        next = RETRY_MS;
        return;
      }
      const epoch = app.epoch;
      const sid = app.sid;
      const { status, result } = await request("state", {}, POLL_TIMEOUT_MS);
      if (app.ended) return;
      if (status === 0) {
        setLost(true);
        next = RETRY_MS;
        return;
      }
      setLost(false);
      if (status === 404) {
        end("ended");
        return;
      }
      if (status === 410) {
        end("kicked");
        return;
      }
      if (status === 401) {
        // Slot expired (screen off, WLAN gone): silently log in again.
        if (app.sid === sid) app.sid = null;
        next = 100;
        return;
      }
      if (status === 200 && result && result.ok) {
        // A command came in between: this state may be older than its answer.
        if (epoch !== app.epoch) {
          next = 0;
          return;
        }
        await applyState(result.data);
        return;
      }
      next = RETRY_MS;
    } finally {
      app.polling = false;
      schedule(next);
    }
  }

  // Error if claim returned no id: final state silent, the network error is shown in the bar.
  function claimError() {
    return app.ended ? silentError() : keyError(app.lost ? "remote.lost" : "error.internal");
  }

  // A command to the session. Returns data, throws an error with the text key on ok=false.
  // Without a value 15 s apply; only the job start (cal_cross_confirm) runs without a time limit, it waits for the job to be accepted.
  // If the limit expires, the message "lost" appears, the state poll shows the result afterwards.
  async function send(name, body, timeoutMs) {
    if (app.ended) throw silentError();
    if (!app.sid && !(await claim())) throw claimError();
    const { status, result } = await request(name, body, timeoutMs ?? (name === "cal_cross_confirm" ? 0 : COMMAND_TIMEOUT_MS));
    app.epoch += 1;
    refreshNow();
    if (status === 0) {
      setLost(true);
      throw keyError("remote.lost");
    }
    setLost(false);
    if (status === 200 && result) {
      if (result.ok) return result.data;
      throw keyError(result.error || "error.internal");
    }
    if (status === 404) {
      end("ended");
      throw silentError();
    }
    if (status === 410) {
      end("kicked");
      throw silentError();
    }
    if (status === 401) {
      // The command was not executed. Log in again, but do not repeat it by itself (movement).
      app.sid = null;
      if (!(await claim())) throw claimError();
      throw keyError(tk("remote.repeat"));
    }
    throw keyError((result && result.error) || "error.internal");
  }

  // Command that may return a step: the assistant shows it at once, without waiting for the poll.
  async function step(name, body) {
    const data = await send(name, body);
    if (app.state) {
      if (isStep(data)) {
        app.state.calibration_step = data;
        app.state.calibration_flow = flowOf(data.key) || app.state.calibration_flow;
      } else if (name === "cal_ack" || name === "cal_cancel") {
        app.state.calibration_step = null;
        app.state.calibration_flow = null;
      }
    }
    return data;
  }

  // One tap, one command: until the answer all buttons except the emergency stop are locked.
  async function run(fn) {
    if (app.busy || app.ended) return;
    app.busy = true;
    render();
    try {
      await fn();
    } catch (err) {
      showError(err);
    } finally {
      app.busy = false;
      render();
    }
  }

  async function applyState(s) {
    // Homing finished, without "OK" (30.11.2026): the assistant disappears, a message says so.
    const before = app.state && app.state.calibration_step ? app.state.calibration_step.key : "";
    const after = s && s.calibration_step ? s.calibration_step.key : "";
    if (before.startsWith("home.") && !after.startsWith("home.") && s && s.homed && !s.homing) {
      message(tk("home.done"), "info");
    }
    // Offset cross cut (01.12.2026), also without "OK".
    if (before === "cross.cutting" && !after.startsWith("cross.") && s && s.cross_cut) {
      message(tk("cross.done"), "info");
    }
    if (s && s.language && s.language !== i18n.lang) {
      try {
        await i18n.use(s.language);
      } catch (err) {
        console.warn(err);
      }
      ui.shownSig = null;
    }
    app.state = s;
    render();
  }

  // Final states and messages

  function setLost(lost) {
    if (app.lost === lost) return;
    app.lost = lost;
    ui.lost.hidden = !lost || !!app.ended;
  }

  function end(kind) {
    if (app.ended) return;
    app.ended = kind;
    app.sid = kind === "busy" ? null : app.sid;
    if (app.timer !== null) clearTimeout(app.timer);
    app.timer = null;
    if (app.dialog) app.dialog(null);
    ui.lost.hidden = true;
    renderEnd();
    render();
  }

  function renderEnd() {
    const keys = { busy: tk("remote.busy"), ended: tk("remote.ended"), kicked: tk("remote.kicked") };
    ui.end.hidden = !app.ended;
    ui.controls.hidden = !!app.ended;
    ui.messages.hidden = !!app.ended;
    ui.status.hidden = !!app.ended;
    ui.endText.textContent = app.ended ? t(keys[app.ended]) : "";
    // Only "taken" may try again. After "Disconnected" scan the QR code again first.
    ui.retry.hidden = app.ended !== "busy";
  }

  function retry() {
    if (app.ended !== "busy") return;
    app.ended = null;
    renderEnd();
    render();
    schedule(0);
  }

  // Messages: kind "error" and "sticky" stay until tapped away, "info" disappears after a short time.
  function message(key, kind, params) {
    for (const node of [...ui.messages.children]) {
      if (node.dataset.key === key) node.remove();
    }
    const close = el("button", { type: "button", class: "msg-close", text: t("remote.dismiss") });
    const node = el("div", { class: "msg msg-" + kind, role: kind === "info" ? "status" : "alert" },
      el("span", { class: "msg-text", text: text(key, params) }), close);
    node.dataset.key = key;
    close.addEventListener("click", () => node.remove());
    node.dataset.kind = kind;
    ui.messages.prepend(node);
    // At most three messages, the oldest go first. Lasting hints (sticky) are never pushed out.
    while (ui.messages.children.length > 3) {
      const older = [...ui.messages.children].reverse().find((n) => n !== node && n.dataset.kind !== "sticky");
      if (!older) break;
      older.remove();
    }
    if (kind === "info") setTimeout(() => node.remove(), INFO_MS);
  }

  function showError(err) {
    if (err && err.silent) return;
    const key = typeof err === "string" ? err : (err && err.key) || "error.internal";
    if (!(err && err.key) && typeof err !== "string") console.error(err);
    // The network error is already shown in the bar.
    if (key === "remote.lost") return;
    message(key, "error");
  }

  // Warning dialog without cutter: Escape or a tap beside it means cancel.
  // Quickly tapping on "Bed up" must not confirm: "Cancel" is at the top, where the finger
  // lands, and "Cutter is removed" below it is locked for the first CONFIRM_DELAY_MS.
  function confirmNoCutter() {
    return confirmDialog(tk("offset.confirm_no_cutter"), tk("offset.no_cutter_yes"));
  }

  // Question with "Cancel" at the top and the confirming button below it, the latter briefly locked.
  function confirmDialog(textKey, yesKey) {
    if (app.dialog) app.dialog(null);
    return new Promise((resolve) => {
      const no = el("button", { type: "button", id: "dlg-cancel", text: t("dialog.cancel") });
      const yes = el("button", { type: "button", class: "danger", id: "dlg-yes", text: t(yesKey) });
      const openedAt = Date.now();
      yes.disabled = true;
      setTimeout(() => { yes.disabled = false; }, CONFIRM_DELAY_MS);
      const box = el("div", { class: "dialog", role: "dialog", "aria-modal": "true" },
        el("p", { class: "dialog-text", text: t(textKey) }),
        el("div", { class: "buttons column" }, no, yes));
      const overlay = el("div", { class: "dialog-overlay" }, box);

      function close(value) {
        if (app.dialog !== close) return;
        app.dialog = null;
        document.removeEventListener("keydown", onKey, true);
        overlay.remove();
        resolve(value);
      }

      function onKey(event) {
        if (event.key === "Escape") {
          event.preventDefault();
          close(null);
        }
      }

      yes.addEventListener("click", () => {
        if (yes.disabled || Date.now() - openedAt < CONFIRM_DELAY_MS) return;
        close("yes");
      });
      no.addEventListener("click", () => close(null));
      overlay.addEventListener("click", (event) => { if (event.target === overlay) close(null); });
      document.addEventListener("keydown", onKey, true);
      app.dialog = close;
      document.body.append(overlay);
      no.focus();
    });
  }

  // Actions

  function jog(axis, delta) {
    return run(async () => {
      try {
        await send("jog", { axis, delta });
      } catch (err) {
        if (!err || err.key !== "offset.confirm_no_cutter") throw err;
        // Move into the safety band: only after the explicit confirmation "Cutter removed", then repeat once.
        if ((await confirmNoCutter()) !== "yes") return;
        await send("cal_offset_unlock_z");
        await send("jog", { axis, delta });
      }
    });
  }

  function lift() {
    return run(() => send("lift"));
  }

  function park() {
    return run(() => send("park"));
  }

  function maintenance() {
    return run(() => send("goto_maintenance"));
  }

  function start(name) {
    return run(() => step(name));
  }

  function onAction(action) {
    const s = app.state;
    const current = s ? s.calibration_step : null;
    if (!current) return;
    if (action === "done") {
      run(() => step("cal_ack"));
      return;
    }
    const spec = (ACTIONS[current.key] || {})[action];
    if (!spec) return;
    if (spec.checks) {
      if (!ui.checkSafety.checked) return;
      run(() => step(spec.method, { safety: true }));
    } else {
      run(() => step(spec.method));
    }
  }

  function onCancel() {
    const s = app.state;
    const key = s && s.calibration_step ? s.calibration_step.key : null;
    run(async () => {
      await step("cal_cancel");
      // After cancelling the offset measurement the hint stays until it is tapped away.
      if (key && CANCEL_HINTS[key]) message(CANCEL_HINTS[key], "sticky");
    });
  }

  // The emergency stop does not depend on app.busy and does not lock itself: it must also work during the
  // cross cut and may be repeated at any time as long as stop_enabled applies.
  // Every request has a short time limit, a hanging request holds nothing.
  async function onStop() {
    if (app.ended) return;
    try {
      await send("stop", {}, STOP_TIMEOUT_MS);
    } catch (err) {
      // Without an answer (network, time limit) it is open whether the stop arrived: that must be visible.
      if (err && err.key === "remote.lost") message(tk("remote.stop_unconfirmed"), "error");
      else showError(err);
    }
  }

  // Free the slot when leaving the page. sendBeacon cannot set a header, so the id goes in the body.
  function leave() {
    if (!app.sid || app.ended) return;
    const body = JSON.stringify({ session: app.sid });
    app.sid = null;
    try {
      if (navigator.sendBeacon && navigator.sendBeacon("api/leave", body)) return;
    } catch (err) {
      console.warn(err);
    }
    fetch("api/leave", { method: "POST", body, keepalive: true }).catch(() => {});
  }

  // Display

  function render() {
    if (!ui.controls) return;
    const s = app.state;
    const l = seizuLocks(s);
    renderStatus(s);
    renderAssistant(s, l);
    renderJog(s, l);
    renderStop(s);
  }

  function renderStatus(s) {
    if (!s) {
      ui.connText.textContent = t("conn.connecting");
      ui.connDot.className = "dot off";
      ui.position.textContent = "";
      return;
    }
    ui.connText.textContent = t("remote.printer", { status: s.connected ? t("conn.connected") : t("conn.disconnected") });
    ui.connDot.className = "dot " + (s.connected ? "ok" : "off");
    if (s.position_state === "known" && s.position) {
      const [x, y, z] = s.position;
      ui.position.textContent = t("jog.position", { x: fmt(x, 2), y: fmt(y, 2), z: fmt(z, 2) });
    } else {
      ui.position.textContent = t("motion.position_unknown");
    }
  }

  function flowTitle(s, flow) {
    const name = FLOWS[flow] ? t(FLOWS[flow]) : t("cal.status");
    const g = s.guide || { active: false };
    return g.active ? t("cal.guide_step", { n: g.n, total: g.total, name }) : name;
  }

  function hintLines(node, items) {
    node.replaceChildren(...items.map(([key, cls, params]) => el("div", { class: cls || "", text: t(key, params) })));
  }

  // Remaining keep-awake time (keep_awake_left_s) as a hint line, as on the PC.
  function keepAwakeHint(seconds) {
    const minutes = Math.ceil(seconds / 60);
    if (minutes >= 60) return [tk("motion.keep_awake_h"), "", { h: Math.floor(minutes / 60), min: minutes % 60 }];
    return [tk("motion.keep_awake_min"), "", { min: minutes }];
  }

  function stepText(step) {
    const text = t(step.key);
    return step.remaining === null || step.remaining === undefined ? text : text + " " + t("cal.remaining", { n: step.remaining });
  }

  function renderAssistant(s, l) {
    const step = s ? s.calibration_step || null : null;
    const flow = s ? s.calibration_flow || (step ? flowOf(step.key) : null) : null;
    const running = flow !== null || step !== null;
    ui.flow.hidden = !running;
    ui.starts.hidden = running;
    const job = !!(s && s.job_active);
    const connected = !!(s && s.connected);

    if (running) {
      ui.flowTitle.textContent = flowTitle(s, flow);
      // During the countdown (remaining) the remaining time is appended to the text.
      ui.flowText.textContent = step ? stepText(step) : "";
      ui.flowText.hidden = !step;
      ui.flowWarning.textContent = step && step.warning ? t(step.warning) : "";
      ui.flowWarning.hidden = !(step && step.warning);
      const withChecks = !!step && step.key === "cross.confirm_cut";
      ui.flowChecks.hidden = !withChecks;
      if (!withChecks) ui.checkSafety.checked = false;
      ui.checkSafety.disabled = app.busy || job;

      // Rebuild the buttons only on a new step or a new language, otherwise a tap is lost during the poll.
      const sig = JSON.stringify([step ? step.key : null, step ? step.actions : null, step ? !!step.locked : false, i18n.lang]);
      if (ui.shownSig !== sig) {
        ui.shownSig = sig;
        ui.actionButtons = [];
        for (const action of step ? step.actions : []) {
          let label;
          if (action === "done") label = t("cal.ok");
          else {
            const spec = (ACTIONS[step.key] || {})[action];
            if (!spec) continue;
            label = t(spec.label);
          }
          const b = el("button", { type: "button", id: "action-" + action, class: "primary", text: label });
          b.dataset.action = action;
          b.addEventListener("click", () => onAction(action));
          ui.actionButtons.push(b);
        }
        ui.cancel.textContent = t("cal.cancel");
        // As long as homing is running (locked), there is no cancel.
        ui.flowActions.replaceChildren(...ui.actionButtons, ...(isDone(step) || (step && step.locked) ? [] : [ui.cancel]));
      }
      const checked = ui.checkSafety.checked;
      for (const b of ui.actionButtons) {
        const action = b.dataset.action;
        // Without a connection only "Cancel" stays free, every other step would move the printer.
        b.disabled = app.busy || (action !== "done" && (job || !connected)) || (action === "confirm" && withChecks && !checked);
      }
      ui.cancel.disabled = app.busy || job;
      ui.flowActions.hidden = !!step && JOG_STEPS.includes(step.key);
      return;
    }

    ui.shownSig = null;
    const m = s && s.missing ? s.missing : { home: false, z: false };
    const known = connected && s.position_state === "known";
    const hasZ = !!s && s.z_contact !== null && s.z_contact !== undefined;
    const blocked = !s || job || app.busy || !!s.homing;
    const lines = [];
    if (s) {
      if (m.home) lines.push([tk("cal.guide_missing_home")]);
      if (m.z) lines.push([tk("cal.guide_missing_z")]);
      if (!m.home && !m.z) lines.push([tk("cal.guide_complete"), "done"]);
    }
    hintLines(ui.missing, lines);
    // "Calibrate step by step" only if something is missing.
    ui.guide.hidden = !(m.home || m.z);
    ui.guide.disabled = blocked || !connected || (s.guide && s.guide.active);
    ui.home.disabled = blocked || !l.home;
    ui.zStart.disabled = blocked || !known;
    ui.crossStart.disabled = blocked || !known || !hasZ;
    ui.offsetStart.disabled = blocked || !known || !hasZ;
    ui.limitsStart.disabled = blocked || !known;

    const hints = [];
    if (s && !connected) hints.push([tk("printer.not_connected"), "warning"]);
    else if (job) hints.push([tk("motion.job_active")]);
    else if (s && s.reference_lost_idle) hints.push([tk("motion.reference_lost_idle"), "warning"]);
    else if (s && !known) hints.push([tk("motion.position_unknown")]);
    else if (s && !hasZ) hints.push([tk("cal.no_z_calibration")]);
    if (s && s.keep_awake_left_s !== null && s.keep_awake_left_s !== undefined) hints.push(keepAwakeHint(s.keep_awake_left_s));
    hintLines(ui.startHints, hints);
  }

  function renderJog(s, l) {
    const lock = app.busy || !!app.dialog;
    for (const b of ui.xyButtons) b.disabled = lock || !l.xy;
    for (const b of ui.zButtons) b.disabled = lock || !l.z;
    for (const r of ui.stepRadios) r.disabled = !l.xy && !l.z;
    // With the cutter removed Z moves the bed: +Z means bed down, -Z bed up.
    const removed = !!(s && s.cutter_removed);
    ui.zUp.textContent = removed ? t("jog.bed_down") : t("jog.knife_up");
    ui.zDown.textContent = removed ? t("jog.bed_up") : t("jog.knife_down");
    ui.lift.disabled = lock || !l.lift;
    // During the offset measurement without cutter parking is locked (locks.js).
    ui.park.disabled = lock || !l.park;
    ui.maint.disabled = lock || !l.maint;
    // End of the jog steps (Z, offset, determine limits), same rules as in the assistant.
    const step = s ? s.calibration_step || null : null;
    const inStep = !!step && JOG_STEPS.includes(step.key);
    ui.jogFlow.hidden = !inStep;
    if (inStep) {
      const job = !!(s && s.job_active);
      const spec = (ACTIONS[step.key] || {}).finish;
      ui.jogFinish.textContent = t(spec ? spec.label : "cal.finish");
      ui.jogFinish.disabled = app.busy || job || !(s && s.connected);
      ui.jogCancel.disabled = app.busy || job;
    }

    const hints = [];
    if (l.offline) hints.push([tk("printer.not_connected"), "warning"]);
    if (s && s.job_active) hints.push([tk("motion.job_active")]);
    if (s && l.liftExhausted && !s.job_active) hints.push([tk("motion.lift_exhausted"), "warning"]);
    if (s && s.position_state === "unknown" && !l.liftExhausted && s.lift_budget !== null && s.lift_budget !== undefined) {
      hints.push([tk("jog.lift_budget"), "", { mm: fmt(s.lift_budget, 1) }]);
    }
    if (l.zOnly) hints.push([tk("remote.z_only")]);
    if (l.parkNoCutter) hints.push([tk("jog.park_locked_no_cutter")]);
    hintLines(ui.jogHints, hints);
  }

  function renderStop(s) {
    const job = !!(s && s.job_active);
    ui.stop.disabled = !(s && s.stop_enabled);
    ui.stopHint.hidden = !(job && !s.stop_enabled);
    ui.stopHint.textContent = ui.stopHint.hidden ? "" : t("safety.stop_unavailable");
    // During a job the emergency stop stays at the bottom of the screen.
    document.body.classList.toggle("job", job);
  }

  // Layout

  function stepGroup(root, name, steps, current, onChange) {
    const radios = [];
    for (const value of steps) {
      const input = el("input", { type: "radio", name, value: String(value), id: name + "-" + String(value).replace(".", "_") });
      input.checked = value === current;
      input.addEventListener("change", () => { if (input.checked) onChange(value); });
      radios.push(input);
      root.append(el("label", { class: "step" }, input, el("span", { text: String(value).replace(".", ",") + " mm" })));
    }
    return radios;
  }

  function build() {
    const $ = (id) => document.getElementById(id);
    ui.lost = $("lost-bar");
    ui.status = $("status");
    ui.connDot = $("conn-dot");
    ui.connText = $("conn-text");
    ui.position = $("position");
    ui.messages = $("messages");
    ui.controls = $("controls");
    ui.flow = $("flow");
    ui.flowTitle = $("flow-title");
    ui.flowText = $("flow-text");
    ui.flowWarning = $("flow-warning");
    ui.flowChecks = $("flow-checks");
    ui.checkSafety = $("check-safety");
    ui.flowActions = $("flow-actions");
    ui.starts = $("starts");
    ui.missing = $("missing");
    ui.guide = $("btn-guide");
    ui.home = $("btn-home");
    ui.zStart = $("btn-z");
    ui.crossStart = $("btn-cross");
    ui.offsetStart = $("btn-offset");
    ui.limitsStart = $("btn-limits");
    ui.startHints = $("start-hints");
    ui.jogHints = $("jog-hints");
    ui.lift = $("btn-lift");
    ui.park = $("btn-park");
    ui.maint = $("btn-maint");
    ui.stop = $("btn-stop");
    ui.stopHint = $("stop-hint");
    ui.end = $("end");
    ui.endText = $("end-text");
    ui.retry = $("btn-retry");
    ui.cancel = el("button", { type: "button", id: "action-cancel" });
    ui.actionButtons = [];
    ui.shownSig = null;

    ui.stepRadios = stepGroup($("steps"), "step", STEPS, app.step, (v) => { app.step = v; });
    ui.jogFlow = $("jog-flow-buttons");
    ui.jogFinish = $("jog-finish");
    ui.jogCancel = $("jog-cancel");
    ui.jogFinish.addEventListener("click", () => onAction("finish"));
    ui.jogCancel.addEventListener("click", onCancel);

    const xMinus = $("jog-x-minus");
    const xPlus = $("jog-x-plus");
    const yMinus = $("jog-y-minus");
    const yPlus = $("jog-y-plus");
    xMinus.addEventListener("click", () => jog("x", -app.step));
    xPlus.addEventListener("click", () => jog("x", app.step));
    yMinus.addEventListener("click", () => jog("y", -app.step));
    yPlus.addEventListener("click", () => jog("y", app.step));
    ui.xyButtons = [xMinus, xPlus, yMinus, yPlus];
    // Z grows with the distance from bed to blade: "Knife up" is +Z.
    ui.zUp = $("jog-z-up");
    ui.zDown = $("jog-z-down");
    ui.zUp.addEventListener("click", () => jog("z", app.step));
    ui.zDown.addEventListener("click", () => jog("z", -app.step));
    ui.zButtons = [ui.zUp, ui.zDown];

    ui.lift.addEventListener("click", lift);
    ui.park.addEventListener("click", park);
    ui.maint.addEventListener("click", maintenance);
    ui.guide.addEventListener("click", () => start("guide_start"));
    ui.home.addEventListener("click", () => start("home_start"));
    ui.zStart.addEventListener("click", () => start("cal_z_start"));
    ui.crossStart.addEventListener("click", () => start("cal_cross_start"));
    ui.offsetStart.addEventListener("click", () => start("cal_offset_start"));
    ui.limitsStart.addEventListener("click", () => start("cal_limits_start"));
    ui.checkSafety.addEventListener("change", render);
    ui.cancel.addEventListener("click", onCancel);
    ui.stop.addEventListener("click", onStop);
    ui.retry.addEventListener("click", retry);
    // A long press opens no context menu and repeats nothing.
    document.addEventListener("contextmenu", (event) => {
      if (event.target.closest("button")) event.preventDefault();
    });
    // A held Enter or space key does not trigger a series of clicks, only the first press counts.
    document.addEventListener("keydown", (event) => {
      if (!event.repeat || (event.key !== "Enter" && event.key !== " ")) return;
      if (event.target && event.target.closest && event.target.closest("button")) {
        event.preventDefault();
        event.stopPropagation();
      }
    }, true);
  }

  document.addEventListener("DOMContentLoaded", async () => {
    build();
    window.addEventListener("pagehide", leave);
    // Back from the browser cache: the slot is free, polling logs in again.
    window.addEventListener("pageshow", (event) => { if (event.persisted) schedule(0); });
    try {
      await i18n.use(i18n.DEFAULT_LANG);
    } catch (err) {
      console.warn(err);
    }
    render();
    poll();
  });
})();
