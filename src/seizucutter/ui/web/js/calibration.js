// Tab Calibration, built like the phone page (29.11.2026): box "Calibration" with the start buttons
// (step by step, homing, Z calibration, offset cross, measure offset, determine limits) or the
// running procedure, below it "Move" (jog.js), "Calibration result" with "Discard Z calibration" and
// "Offset by hand". Since 02.12.2026 the procedure "Determine limits" replaces the box "Limits left and front".
// The assistant shows CalStep.key as text, CalStep.warning as a warning and CalStep.actions as buttons, plus
// "Cancel" (cal_cancel). The action "done" ends a procedure.
// Provided for jog.js: seizu.cal = {flow, stepKey, active, busy, start(flow), act(action), cancel()}, on a change the DOM event
// "seizu:cal". Z calibration and offset measurement always use the default point (point selection removed on 29.11.2026).
(function () {
  "use strict";

  const FLOWS = {
    home: { title: tk("cal.flow_home"), method: "home_start" },
    z: { title: tk("cal.flow_z"), method: "cal_z_start" },
    cross: { title: tk("cal.flow_cross"), method: "cal_cross_start" },
    offset: { title: tk("cal.flow_offset"), method: "cal_offset_start" },
    limits: { title: tk("cal.flow_limits"), method: "cal_limits_start" },
  };

  // Button per step and action. checks: confirmations as in the start dialog (spec 9.4).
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

  // In these steps "Done" and "Cancel" are in the box "Move" (jog.js), here only the text (30.11.2026).
  const JOG_STEPS = ["z.jog_to_contact", "offset.jog_to_mark", "limits.front_left", "limits.back_right"];
  // Hint after cancelling, per step.
  const CANCEL_HINTS = {
    "offset.remove_cutter": tk("offset.canceled"),
    "offset.jog_to_mark": tk("offset.canceled"),
    "limits.front_left": tk("limits.canceled"),
    "limits.back_right": tk("limits.canceled"),
  };

  const cal = {
    flow: null,       // "home", "z", "offset" or null
    step: null,       // last CalStep {key, actions, warning} or null
    busy: false,
    verifying: false,
    eventSeq: 0,      // counts steps that Python reports by itself (cal.step)
  };
  const ui = {};

  // Missing calibrations and the run come from the session (state.missing, state.guide).
  function missing() {
    const s = seizu.state;
    return s && s.missing ? s.missing : { home: false, z: false };
  }

  function guideState() {
    const s = seizu.state;
    return s && s.guide ? s.guide : { active: false, n: 0, total: 0 };
  }

  // Title of the assistant, with a step counter in the run.
  function flowTitle() {
    const name = t(FLOWS[cal.flow].title);
    const g = guideState();
    return g.active ? t("cal.guide_step", { n: g.n, total: g.total, name }) : name;
  }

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
    return Number(value).toFixed(digits);
  }

  function isDone(step) {
    return !!step && step.actions.length === 1 && step.actions[0] === "done";
  }

  function flowOf(key) {
    const prefix = String(key).split(".")[0];
    return prefix in FLOWS ? prefix : null;
  }

  // A procedure is running (also a procedure whose step the UI does not know, for example after reloading).
  function active() {
    return cal.flow !== null && !isDone(cal.step);
  }

  function notify() {
    document.dispatchEvent(new CustomEvent("seizu:cal", { detail: { flow: cal.flow, step: cal.step } }));
  }

  function setStep(step) {
    cal.step = step;
    cal.flow = step ? flowOf(step.key) : null;
    render();
    notify();
  }

  function clearStep() {
    cal.step = null;
    cal.flow = null;
    render();
    notify();
  }

  // Calls a method that returns a CalStep. If a job starts meanwhile (cross of the offset measurement),
  // refreshWhile keeps the emergency stop up to date.
  async function runStep(method, ...args) {
    if (cal.busy) return;
    cal.busy = true;
    render();
    const seq = cal.eventSeq;
    try {
      const call = seizu.call(method, ...args);
      const step = await (seizu.refreshWhile ? seizu.refreshWhile(call) : call);
      // If a later step already arrived as an event during the call (end of the cross job), that one applies.
      if (cal.eventSeq === seq) setStep(step);
    } catch (err) {
      seizu.showError(err);
      if (err.key === "cal.not_active") clearStep();
    } finally {
      cal.busy = false;
      render();
    }
    await seizu.refresh().catch((err) => console.warn(err));
  }

  // Call without a CalStep (soft limit, discard, offset by hand).
  async function runPlain(method, args, infoKey) {
    if (cal.busy) return false;
    cal.busy = true;
    render();
    let done = false;
    try {
      await seizu.call(method, ...args);
      if (infoKey) seizu.showInfo(infoKey);
      done = true;
    } catch (err) {
      seizu.showError(err);
    } finally {
      cal.busy = false;
      render();
    }
    await seizu.refresh().catch((err) => console.warn(err));
    return done;
  }

  // Starts the run, the session selects the first missing procedure.
  function startGuide() {
    return runStep("guide_start");
  }

  // OK on a done step: the session acknowledges, in the run the Z calibration may follow.
  async function ackStep() {
    if (cal.busy) return;
    cal.busy = true;
    render();
    const seq = cal.eventSeq;
    try {
      const next = await seizu.call("cal_ack");
      if (cal.eventSeq === seq) {
        if (next && next.key) setStep(next);
        else clearStep();
      }
    } catch (err) {
      seizu.showError(err);
    } finally {
      cal.busy = false;
      render();
    }
    await seizu.refresh().catch((err) => console.warn(err));
  }

  function start(flow) {
    const spec = FLOWS[flow];
    if (!spec) return;
    return runStep(spec.method);
  }

  async function onCancel() {
    if (cal.busy) return;
    cal.busy = true;
    render();
    try {
      const key = cal.step ? cal.step.key : null;
      await seizu.call("cal_cancel");
      clearStep();
      // After cancelling the offset measurement only a hint, cross, Z and job start remind of mounting.
      if (key && CANCEL_HINTS[key]) seizu.showInfo(CANCEL_HINTS[key]);
    } catch (err) {
      seizu.showError(err);
    } finally {
      cal.busy = false;
      render();
    }
    await seizu.refresh().catch((err) => console.warn(err));
  }

  function onAction(action) {
    const step = cal.step;
    if (!step) return;
    if (action === "done") {
      ackStep();
      return;
    }
    const spec = (ACTIONS[step.key] || {})[action];
    if (!spec) return;
    if (spec.checks) {
      if (!ui.checkSafety.checked) return;
      runStep(spec.method, true);
    } else {
      runStep(spec.method);
    }
  }

  // State

  function sameStep(a, b) {
    return !!a && !!b && a.key === b.key && JSON.stringify(a.actions) === JSON.stringify(b.actions);
  }

  // If the step in the state differs from the one displayed, it is rechecked with a fresh get_state
  // (an older state may arrive after our own call). Only then is the assistant adjusted,
  // so steps triggered by the phone appear as well.
  async function verifyFlow() {
    if (cal.verifying) return;
    cal.verifying = true;
    const shown = cal.step;
    const seq = cal.eventSeq;
    try {
      const fresh = await seizu.call("get_state");
      if (cal.busy || cal.step !== shown || cal.eventSeq !== seq) return;
      const step = fresh.calibration_step || null;
      const flow = fresh.calibration_flow || null;
      if (step && step.key && !sameStep(step, cal.step)) setStep(step);
      else if (!step && flow === null && cal.step) clearStep();
      else if (!step && flow !== null && flow !== cal.flow) {
        cal.flow = flow;
        cal.step = null;
        render();
        notify();
      }
    } catch (err) {
      console.warn(err);
    } finally {
      cal.verifying = false;
    }
  }

  function onState(s) {
    if (!cal.busy) {
      const step = s.calibration_step || null;
      const flow = s.calibration_flow || null;
      const shownFlow = cal.flow;
      const differs = step ? !sameStep(step, cal.step) : (flow !== shownFlow || (cal.step && flow === null));
      if (differs) verifyFlow();
    }
    render();
  }

  // Display

  // The assistant is at the top of the tab, the start buttons further down. So that the hint does not
  // sit unnoticed outside the view, the tab scrolls to the top on every new step.
  function scrollToAssistant() {
    if (ui.panel) ui.panel.scrollTo({ top: 0, behavior: "smooth" });
  }

  // Narrow bar at the top of the tab while an assistant is running and its hint is not fully visible.
  function updateBar() {
    if (!ui.bar) return;
    const step = cal.step;
    let show = cal.flow !== null && !!step && !ui.assistant.hidden && !!ui.panel && ui.panel.classList.contains("active");
    if (show) {
      const panel = ui.panel.getBoundingClientRect();
      const hint = (ui.text.hidden ? ui.title : ui.text).getBoundingClientRect();
      show = hint.top < panel.top || hint.bottom > panel.bottom;
    }
    ui.bar.hidden = !show;
    if (!show) return;
    ui.barText.textContent = flowTitle() + ": " + stepText(step);
    ui.barButton.textContent = t("cal.show_assistant");
  }

  function stepText(step) {
    const text = t(step.key);
    return step.remaining === null || step.remaining === undefined ? text : text + " " + t("cal.remaining", { n: step.remaining });
  }

  // Which buttons are free (locks.js), with the procedure displayed.
  function locks(s) {
    return seizuLocks(s, { stepKey: cal.step ? cal.step.key : null, active: active() });
  }

  function hintLines(node, items) {
    node.replaceChildren(...items.map(([key, cls, params]) => el("div", { class: cls || "", text: t(key, params) })));
  }

  // Remaining keep-awake time (keep_awake_left_s) as a hint line, as on the phone page.
  function keepAwakeHint(seconds) {
    const minutes = Math.ceil(seconds / 60);
    if (minutes >= 60) return [tk("motion.keep_awake_h"), "", { h: Math.floor(minutes / 60), min: minutes % 60 }];
    return [tk("motion.keep_awake_min"), "", { min: minutes }];
  }

  // Start buttons without a running procedure, same rules as on the phone page.
  function renderStarts(s) {
    const job = !!(s && s.job_active);
    const connected = !!s && s.connected;
    const m = missing();
    const known = connected && s.position_state === "known";
    const hasZ = !!s && s.calibration.z_contact !== null && s.calibration.z_contact !== undefined;
    const blocked = !s || job || cal.busy || !!s.homing;
    const lines = [];
    if (s) {
      if (m.home) lines.push([tk("cal.guide_missing_home")]);
      if (m.z) lines.push([tk("cal.guide_missing_z")]);
      if (!m.home && !m.z) lines.push([tk("cal.guide_complete"), "done"]);
    }
    hintLines(ui.missing, lines);
    // "Calibrate step by step" only if something is missing.
    ui.guideStart.hidden = !(m.home || m.z);
    ui.guideStart.disabled = blocked || !connected || guideState().active;
    ui.homeStart.disabled = blocked || !locks(s).home;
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

  function renderAssistant(s) {
    const show = cal.flow !== null;
    ui.assistant.hidden = !show;
    ui.starts.hidden = show;
    // Scroll once per step, not on every countdown tick (new object, same key).
    const stepKey = cal.step ? cal.step.key : null;
    if (show && cal.step && ui.scrolledStep !== stepKey) {
      ui.scrolledStep = stepKey;
      scrollToAssistant();
    }
    if (!show) {
      // Procedure ended: a restart with the same first key scrolls again and rebuilds the buttons.
      ui.scrolledStep = null;
      ui.shownSig = null;
      renderStarts(s);
      updateBar();
      return;
    }
    const job = !!(s && s.job_active);
    // Without a connection only "Cancel" stays free, every other step would move the printer.
    const offline = !s || !s.connected;
    const step = cal.step;
    ui.title.textContent = flowTitle();
    // During the countdown (remaining) the remaining time is appended to the text.
    ui.text.textContent = step ? stepText(step) : "";
    ui.text.hidden = !step;
    ui.warning.textContent = step && step.warning ? t(step.warning) : "";
    ui.warning.hidden = !(step && step.warning);
    const withChecks = !!step && step.key === "cross.confirm_cut";
    ui.checks.hidden = !withChecks;
    if (!withChecks) ui.checkSafety.checked = false;
    ui.checkSafety.disabled = cal.busy || job;

    // Rebuild the buttons only for a new step or a new language, otherwise a click is lost
    // during an update.
    // The countdown reports a new step every second, the buttons stay as they are.
    const stepSig = JSON.stringify(step ? [step.key, step.actions, !!step.locked] : null);
    if (ui.shownSig !== stepSig || ui.shownLang !== i18n.lang) {
      ui.shownSig = stepSig;
      ui.shownLang = i18n.lang;
      ui.actionButtons = [];
      for (const action of step ? step.actions : []) {
        let label;
        if (action === "done") label = t("cal.ok");
        else {
          const spec = (ACTIONS[step.key] || {})[action];
          if (!spec) continue;
          label = t(spec.label);
        }
        const b = el("button", { type: "button", id: "cal-action-" + action, class: "primary", text: label });
        b.dataset.action = action;
        b.addEventListener("click", () => onAction(action));
        ui.actionButtons.push(b);
      }
      // As long as homing is running (locked), there is no cancel.
      ui.actions.replaceChildren(...ui.actionButtons, ...(isDone(step) || (step && step.locked) ? [] : [ui.cancel]));
    }
    const checked = ui.checkSafety.checked;
    for (const b of ui.actionButtons) {
      const action = b.dataset.action;
      b.disabled = cal.busy || (action !== "done" && (job || offline)) || (action === "confirm" && withChecks && !checked);
      b.title = action !== "done" && offline && !job ? t("printer.not_connected") : "";
    }
    // The button is not always in the DOM, data-i18n does not reach it then.
    ui.cancel.textContent = t("cal.cancel");
    ui.cancel.disabled = cal.busy || job;
    ui.cancel.title = job ? t("motion.job_active") : "";
    ui.actions.hidden = !!step && JOG_STEPS.includes(step.key);
    updateBar();
    // jog.js shows the same buttons in the JOG_STEPS, their state depends on cal.busy.
    notify();
  }

  function formatDate(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    try {
      return d.toLocaleString(i18n.lang, { dateStyle: "medium", timeStyle: "short" });
    } catch (err) {
      return d.toLocaleString();
    }
  }

  function renderStatus(s) {
    const lines = [];
    if (s) {
      const c = s.calibration;
      if (c.z_contact === null || c.z_contact === undefined) {
        lines.push(el("div", { text: t("cal.z_none") }));
      } else {
        const xy = c.z_contact_xy || [0, 0];
        lines.push(el("div", { text: t("cal.z_value", {
          z: fmt(c.z_contact, 3), date: formatDate(c.z_contact_time), x: fmt(xy[0], 1), y: fmt(xy[1], 1),
        }) }));
        if (s.z_calibration_suspect) lines.push(el("div", { class: "file-warning", text: t("job.z_calibration_suspect") }));
      }
      // During the offset measurement the old value no longer applies, from "Mount the cutter" on the new one is fixed.
      const measuring = cal.flow === "offset" && active() && !!cal.step;
      lines.push(el("div", { text: measuring
        ? t("cal.offset_measuring")
        : t("cal.offset_value", { x: fmt(c.knife_offset[0], 3), y: fmt(c.knife_offset[1], 3) }) }));
      lines.push(el("div", { text: t("cal.soft_value", {
        left: fmt(c.soft.left, 2), front: fmt(c.soft.front, 2), right: fmt(c.soft.right, 2), back: fmt(c.soft.back, 2),
      }) }));
    }
    ui.status.replaceChildren(...lines);
  }

  function setInput(input, value) {
    if (document.activeElement !== input && !input.dataset.dirty) input.value = value;
  }

  function render() {
    if (!ui.root) return;
    const s = seizu.state;
    renderAssistant(s);
    renderStatus(s);

    const job = !s || !!s.job_active || !!s.homing;
    // Without a connection no procedure that moves the printer starts.
    const known = !!s && s.connected && s.position_state === "known";
    const hasZ = !!s && s.calibration.z_contact !== null && s.calibration.z_contact !== undefined;
    // While a procedure runs no other one starts, only after cancel or done.
    const blocked = job || cal.busy || active();
    ui.zDiscard.disabled = blocked || !hasZ;
    ui.offsetX.disabled = blocked;
    ui.offsetY.disabled = blocked;
    ui.offsetSave.disabled = blocked;
    if (s) {
      setInput(ui.offsetX, fmt(s.calibration.knife_offset[0], 3));
      setInput(ui.offsetY, fmt(s.calibration.knife_offset[1], 3));
    }
  }

  // Actions of the sections

  async function onDiscard() {
    const choice = await seizu.dialog({
      textKey: tk("cal.z_discard_confirm"),
      buttons: [
        { key: tk("cal.z_discard"), value: "discard", danger: true },
        { key: tk("dialog.cancel"), value: null },
      ],
      focusValue: null,
    });
    if (choice === "discard") runPlain("cal_z_discard", [], tk("cal.z_discarded"));
  }

  function readNumber(input) {
    const raw = input.value.trim().replace(",", ".");
    const n = raw === "" ? NaN : Number(raw);
    return Number.isFinite(n) ? n : null;
  }

  async function onOffsetSave() {
    const x = readNumber(ui.offsetX);
    const y = readNumber(ui.offsetY);
    if (x === null || y === null) {
      seizu.showError(tk("file.invalid_number"));
      return;
    }
    if (await runPlain("cal_offset_set", [x, y], tk("cal.offset_saved"))) {
      delete ui.offsetX.dataset.dirty;
      delete ui.offsetY.dataset.dirty;
      render();
    }
  }

  // Layout

  // Box as on the phone page: heading, below it the content.
  function box(id, titleKey, ...children) {
    return el("section", { class: "cal-box", id },
      el("h2", { class: "cal-box-title", "data-i18n": titleKey }), ...children);
  }

  function btn(id, key, cls) {
    const attrs = { type: "button", id, "data-i18n": key };
    if (cls) attrs.class = cls;
    return el("button", attrs);
  }

  function buildAssistant(root) {
    ui.title = el("h2", { class: "cal-box-title" });
    ui.text = el("p", { class: "cal-text", id: "cal-step-text" });
    ui.warning = el("div", { class: "file-warning", id: "cal-step-warning" });
    ui.checkSafety = el("input", { type: "checkbox", id: "cal-check-safety" });
    ui.checkSafety.addEventListener("change", render);
    // As in the start dialog: mandatory notice highlighted, below it the confirmation (R72).
    // Since 01.12.2026 the cutter is confirmed by its own step cross.mount_cutter.
    ui.checks = el("div", { class: "cal-checks" },
      el("p", { class: "safety-notice", "data-i18n": "safety.start_notice" }),
      el("label", { class: "dialog-check" }, ui.checkSafety, el("span", { "data-i18n": "job.confirm_notice" })),
    );
    ui.cancel = btn("cal-cancel", tk("cal.cancel"));
    ui.cancel.addEventListener("click", onCancel);
    ui.actions = el("div", { class: "buttons" });
    ui.assistant = el("div", { class: "cal-assistant", id: "cal-assistant", role: "region" },
      ui.title, ui.text, ui.warning, ui.checks, ui.actions);
    ui.assistant.hidden = true;

    // Without a running procedure: start buttons one below the other as on the phone page.
    ui.missing = el("div", { class: "cal-hint", id: "cal-missing" });
    ui.guideStart = btn("cal-guide", tk("cal.guide"), "primary");
    ui.homeStart = btn("cal-home", tk("jog.home"));
    ui.zStart = btn("cal-z-start", tk("cal.flow_z"));
    ui.crossStart = btn("cal-cross-start", tk("cal.flow_cross"));
    ui.offsetStart = btn("cal-offset-start", tk("cal.flow_offset"));
    ui.limitsStart = btn("cal-limits-start", tk("cal.flow_limits"));
    ui.startHints = el("div", { class: "cal-hints", id: "cal-start-hints" });
    ui.guideStart.addEventListener("click", startGuide);
    ui.homeStart.addEventListener("click", () => start("home"));
    ui.zStart.addEventListener("click", () => start("z"));
    ui.crossStart.addEventListener("click", () => start("cross"));
    ui.offsetStart.addEventListener("click", () => start("offset"));
    ui.limitsStart.addEventListener("click", () => start("limits"));
    ui.starts = el("div", { id: "cal-starts" },
      el("h2", { class: "cal-box-title", "data-i18n": "cal.status" }),
      ui.missing,
      el("div", { class: "buttons column" }, ui.guideStart, ui.homeStart, ui.zStart, ui.crossStart, ui.offsetStart, ui.limitsStart),
      ui.startHints);
    root.replaceChildren(el("section", { class: "cal-box", id: "cal-main" }, ui.assistant, ui.starts));

    // The bar hangs in an anchor without height directly in the tab: it sticks to the top when scrolling,
    // lies above the content and shifts nothing.
    ui.panel = root.closest(".tabpanel");
    ui.barText = el("span", { class: "cal-bar-text", id: "cal-bar-text" });
    ui.barButton = el("button", { type: "button", id: "cal-bar-show" });
    ui.barButton.addEventListener("click", scrollToAssistant);
    ui.bar = el("div", { class: "cal-bar", id: "cal-bar", role: "status" }, ui.barText, ui.barButton);
    ui.bar.hidden = true;
    if (ui.panel) {
      ui.panel.insertBefore(el("div", { class: "cal-bar-anchor" }, ui.bar), ui.panel.firstChild);
      ui.panel.addEventListener("scroll", updateBar, { passive: true });
      window.addEventListener("resize", updateBar);
      // When switching to the tab (class active) evaluate the bar again.
      new MutationObserver(updateBar).observe(ui.panel, { attributes: true, attributeFilter: ["class"] });
    }
  }

  function build(root) {
    ui.root = root;
    ui.status = el("div", { class: "cal-status", id: "cal-status" });
    ui.zDiscard = btn("cal-z-discard", tk("cal.z_discard"), "danger");
    ui.zDiscard.addEventListener("click", onDiscard);

    ui.offsetX = el("input", { type: "number", step: "any", id: "cal-offset-x" });
    ui.offsetY = el("input", { type: "number", step: "any", id: "cal-offset-y" });
    for (const input of [ui.offsetX, ui.offsetY]) input.addEventListener("input", () => { input.dataset.dirty = "1"; });
    ui.offsetSave = btn("cal-offset-save", tk("cal.offset_save"));
    ui.offsetSave.addEventListener("click", onOffsetSave);
    const field = (key, input) => el("label", { class: "field" },
      el("span", { class: "label", "data-i18n": key }), input, el("span", { class: "unit", text: "mm" }));

    root.replaceChildren(
      box("cal-result", tk("cal.result"),
        ui.status,
        el("div", { class: "buttons column" }, ui.zDiscard)),
      box("cal-manual", tk("cal.offset_manual"),
        field(tk("cal.offset_x"), ui.offsetX),
        field(tk("cal.offset_y"), ui.offsetY),
        el("div", { class: "buttons" }, ui.offsetSave)),
    );
  }

  seizu.cal = {
    get flow() { return cal.flow; },
    get stepKey() { return cal.step ? cal.step.key : null; },
    get active() { return active(); },
    get busy() { return cal.busy; },
    // Label of "Done" in the box "Move", per step (determine limits: "Take front left").
    get finishLabel() {
      const spec = cal.step ? (ACTIONS[cal.step.key] || {}).finish : null;
      return spec ? spec.label : tk("cal.finish");
    },
    start,
    act: onAction,
    cancel: onCancel,
    missing,
  };

  document.addEventListener("DOMContentLoaded", () => {
    const assistantRoot = document.getElementById("cal-assistant-root");
    const root = document.getElementById("cal-root");
    if (!assistantRoot || !root) return;
    buildAssistant(assistantRoot);
    build(root);
    // Steps that Python reports by itself (offset measurement after the cross).
    seizu.on("cal.step", (step) => {
      if (!step || !step.key) return;
      cal.eventSeq += 1;
      setStep(step);
    });
    // End without "OK": homing (30.11.2026) and offset cross (01.12.2026). Message info,
    // in the run the Z calibration right after homing.
    seizu.on("cal.auto_done", (payload) => {
      cal.eventSeq += 1;
      const following = payload && payload.next;
      if (following && following.key) setStep(following);
      else clearStep();
      seizu.showInfo((payload && payload.info) || tk("home.done"));
    });
    seizu.onState(onState);
    seizu.onLanguage(() => { i18n.apply(assistantRoot); i18n.apply(root); render(); });
    render();
  });
})();
