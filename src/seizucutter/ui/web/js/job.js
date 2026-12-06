// Tab Cutting: start dialog, progress and result of the job. No pause button (spec 13.1, 15.1).
// After "Start cutting" three steps follow in the box "Prepare cutting" as for the offset cross, no popup:
// "Cutter mounted", "Material is in place", then the safety notice and "Use Z calibration" with ticks
// and the actual start button (01.12.2026).
// The start button is locked as long as the preview is locked or being calculated (seizu.preview from
// filepanel.js), during a job and without a connection. Python checks once more before the start (preflight).
(function () {
  "use strict";

  const job = {
    starting: false,
    prep: null,        // null, "mount" (mount the cutter), "place" (place the material) or "confirm" (ticks)
    percent: null,     // last progress from job.progress
    remaining: null,   // last remaining time in minutes from job.progress (mc_remaining_time)
    // After the start the P1S at first still reports the 100 % of the last job (01.12.2026). Only a
    // value below 100 surely belongs to this job, until then the bar shows 0 %.
    fresh: false,
    done: null,        // { name } after "Job finished": the bar stays at 100 % until the next start
    lastName: null,    // name of the running job, for the display after the end
    result: null,      // { key, seen } of the last job end
    errors: [],        // [{ key, seen }] of the last failed start check
  };
  const END_STATES = ["FINISH", "FAILED", "IDLE"];  // like END_STATES in jobs/runner.py
  const ui = {};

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

  function formatDate(iso) {
    if (!iso) return "?";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    try {
      return d.toLocaleString(i18n.lang, { dateStyle: "medium", timeStyle: "short" });
    } catch (err) {
      return d.toLocaleString();
    }
  }

  // Reasons why the start is locked, as text keys. Empty: start possible.
  function blockers() {
    const s = seizu.state;
    const pv = seizu.preview;
    const keys = [];
    if (!s) return [tk("job.status_unknown")];
    if (s.job_active) keys.push(tk("job.not_idle"));
    if (!s.connected) keys.push(tk("job.not_connected"));
    if (!pv || pv.pending) keys.push(tk("file.pending"));
    else if (pv.cutBlocked) {
      const violations = pv.result ? (pv.result.violations || []).length : 0;
      if (pv.error) keys.push(pv.error);
      else if (violations > 0) keys.push(tk("job.violations"));
      else keys.push(tk("job.no_motif"));
    }
    if (s.connected && !s.homed) keys.push(tk("job.no_reference"));
    // homed is true already from the remaining move on, homing locks the start until its end (spec 4).
    if (s.homing) keys.push(tk("motion.homing"));
    if (s.calibration.z_contact === null || s.calibration.z_contact === undefined) keys.push(tk("job.no_z_calibration"));
    return keys;
  }

  // Does the reason still exist according to the current state? null: cannot be read from the state.
  function stillTrue(key) {
    const s = seizu.state;
    if (!s) return null;
    const p = s.printer || {};
    const pv = seizu.preview;
    switch (key) {
      case "job.not_connected": return !s.connected;
      case "job.not_idle": return !s.connected || s.job_active || !END_STATES.includes(p.gcode_state);
      case "job.hms_errors": return !s.connected || (p.hms || []).length > 0;
      case "job.no_sdcard": return !s.connected || !p.sdcard;
      case "job.no_reference":
      case "job.position_unknown": return !s.homed;
      case "motion.homing": return !!s.homing;
      case "machine.hardware_test_pending": return !!(s.profile && s.profile.hardware_test_pending);
      case "job.no_z_calibration": return s.calibration.z_contact === null || s.calibration.z_contact === undefined;
      case "job.violations":
        if (!pv || pv.pending || !pv.result) return null;
        return (pv.result.violations || []).length > 0;
      default: return null;
    }
  }

  // A message only disappears once its reason is fixed again in the state after a confirmation.
  // That way it does not disappear at once if the state does not reflect the check in Python exactly.
  // Reasons the state does not show (for example an upload error) stay until the next start.
  function stale(entry) {
    const now = stillTrue(entry.key);
    if (now === true) entry.seen = true;
    return entry.seen && now === false;
  }

  // Steps before the start, like the steps of Z calibration and offset cross: text and button in the box.
  // The last step holds the safety notice and the ticks, the button starts the cut.
  const PREP = {
    mount: { text: tk("job.mount_cutter"), label: tk("cal.confirm_mounted"), next: "place" },
    place: { text: tk("job.place_material"), label: tk("cal.confirm_material"), next: "confirm" },
    confirm: { text: tk("job.start_title"), label: tk("job.start"), next: null, checks: true },
  };

  function setPrep(step) {
    job.prep = step;
    // The ticks only apply to this one start.
    ui.checkSafety.checked = false;
    ui.checkZ.checked = false;
    render();
  }

  function onStart() {
    if (job.starting || job.prep || blockers().length > 0) return;
    job.done = null;
    setPrep("mount");
  }

  function onPrepCancel() {
    setPrep(null);
  }

  function onPrepConfirm() {
    const step = PREP[job.prep];
    if (!step || job.starting || blockers().length > 0) return;
    if (!step.checks) {
      setPrep(step.next);
      return;
    }
    if (!ui.checkSafety.checked || !ui.checkZ.checked) return;
    setPrep(null);
    startJob();
  }

  async function startJob() {
    // The box is closed before starting: during upload and acceptance the emergency stop stays reachable.
    job.starting = true;
    job.result = null;
    job.errors = [];
    job.percent = null;
    job.remaining = null;
    job.fresh = false;
    job.done = null;
    render();
    try {
      await seizu.refreshWhile(seizu.call("start_job", true, true, true));
    } catch (err) {
      const keys = (err.data && err.data.errors) || [err.key || "error.internal"];
      job.errors = keys.map((key) => ({ key, seen: false }));
      seizu.showError(err);
    } finally {
      job.starting = false;
    }
    await seizu.refresh().catch((err) => console.warn(err));
    render();
  }

  function onEnd(key, payload) {
    // The cross of the offset measurement is shown in the tab Calibration.
    if (payload && payload.service) return;
    job.result = { key, seen: false };
    // The last M73 P100 often only arrives with the job end: on "Job finished" the bar is at 100 %.
    job.done = key === "job.finished" ? { name: job.lastName } : null;
    job.percent = null;
    job.remaining = null;
    render();
  }

  function render() {
    if (!ui.root) return;
    const s = seizu.state;
    const reasons = blockers();
    ui.start.disabled = job.starting || reasons.length > 0;
    const prep = PREP[job.prep];
    ui.start.hidden = !!prep;
    ui.prepBox.hidden = !prep;
    if (prep) {
      ui.prepText.textContent = t(prep.text);
      ui.prepConfirm.textContent = t(prep.label);
      const unchecked = prep.checks && (!ui.checkSafety.checked || !ui.checkZ.checked);
      ui.prepConfirm.disabled = job.starting || reasons.length > 0 || unchecked;
    }
    ui.prepChecks.hidden = !(prep && prep.checks);
    if (prep && prep.checks) {
      ui.prepSuspect.hidden = !(s && s.z_calibration_suspect);
      ui.prepZLabel.textContent = t("job.use_z_calibration", { date: formatDate(s && s.calibration.z_contact_time) });
    }
    const rows = job.starting ? [] : reasons.map((key) => el("div", { class: "file-hint", text: t(key) }));
    // If reference or Z calibration is missing, the way to the guided procedure is shown below once.
    if (!job.starting && (reasons.includes("job.no_reference") || reasons.includes("job.no_z_calibration"))) {
      rows.push(el("div", { class: "file-hint", text: t("job.guide_hint") }));
    }
    ui.reasons.replaceChildren(...rows);

    const running = !!(s && s.job_active);
    if (running && s.active_job) job.lastName = s.active_job;
    const done = !running && !job.starting && job.done;
    ui.progressBox.hidden = !running && !job.starting && !done;
    ui.stopHint.hidden = !!done;
    if (done) {
      ui.jobName.textContent = job.done.name || "";
      ui.progress.value = 100;
      ui.percent.textContent = "100 %";
      ui.remaining.hidden = true;
    }
    if (running || job.starting) {
      ui.jobName.textContent = running && s.active_job ? t("job.running", { name: s.active_job }) : t("job.starting");
      let percent = job.percent !== null ? job.percent : (s && s.printer ? s.printer.percent : 0);
      if (!job.fresh && Number(percent) >= 100) percent = 0;
      ui.progress.value = Math.max(0, Math.min(100, Number(percent) || 0));
      ui.percent.textContent = (Number(percent) || 0) + " %";
      // Remaining time only during the job; the printer only knows whole minutes.
      const rest = job.remaining !== null ? job.remaining : (s && s.printer ? s.printer.remaining_min : null);
      const minutes = running && rest !== null && rest !== undefined ? Number(rest) : NaN;
      ui.remaining.hidden = !(minutes > 0);
      if (minutes > 0) ui.remaining.textContent = t("job.remaining", { n: minutes });
    }

    // Fixed reasons drop out. Reasons already shown above as a current hint are not shown twice.
    if (job.result && stale(job.result)) job.result = null;
    job.errors = job.errors.filter((e) => !stale(e));
    const status = [];
    if (job.result) {
      const key = job.result.key;
      status.push(el("div", { class: key === "job.finished" ? "cut-done" : "file-blocked", text: t(key) }));
    }
    const errors = job.errors.filter((e) => !reasons.includes(e.key));
    if (errors.length > 0) {
      status.push(el("div", { class: "file-blocked", text: t("job.last_start_failed") }));
      for (const e of errors) {
        status.push(el("div", { class: "file-blocked", text: t(e.key) }));
        // The codes as on the printer display, so they can be looked up (05.12.2026).
        if (e.key === "job.hms_errors") {
          const codes = (s && s.printer && s.printer.hms_codes) || [];
          for (const code of codes) status.push(el("div", { class: "file-blocked", text: t("job.hms_code", { code }) }));
        }
      }
    }
    if (s && s.z_calibration_suspect && !running) status.push(el("div", { class: "file-warning", text: t("job.z_calibration_suspect") }));
    ui.status.replaceChildren(...status);
  }

  function build(root) {
    ui.root = root;
    ui.start = el("button", { type: "button", id: "btn-start", class: "primary", "data-i18n": "job.start" });
    ui.start.addEventListener("click", onStart);
    ui.prepText = el("p", { class: "cal-text", id: "cut-prep-text" });
    ui.prepConfirm = el("button", { type: "button", id: "cut-prep-confirm", class: "primary" });
    ui.prepConfirm.addEventListener("click", onPrepConfirm);
    const prepCancel = el("button", { type: "button", id: "cut-prep-cancel", "data-i18n": "cal.cancel" });
    prepCancel.addEventListener("click", onPrepCancel);
    // The safety notice that cannot be switched off is highlighted before all other hints (R72).
    ui.checkSafety = el("input", { type: "checkbox", id: "cut-check-safety" });
    ui.checkSafety.addEventListener("change", render);
    ui.checkZ = el("input", { type: "checkbox", id: "cut-check-z" });
    ui.checkZ.addEventListener("change", render);
    ui.prepSuspect = el("p", { class: "dialog-note warn", "data-i18n": "job.z_calibration_suspect" });
    ui.prepZLabel = el("span");
    ui.prepChecks = el("div", { class: "cal-checks", id: "cut-prep-checks" },
      el("p", { class: "safety-notice", "data-i18n": "safety.start_notice" }),
      ui.prepSuspect,
      el("label", { class: "dialog-check" }, ui.checkSafety, el("span", { "data-i18n": "job.confirm_notice" })),
      el("label", { class: "dialog-check" }, ui.checkZ, ui.prepZLabel),
    );
    ui.prepChecks.hidden = true;
    ui.prepBox = el("div", { class: "cal-box", id: "cut-prep", role: "region" },
      el("h2", { class: "cal-box-title", "data-i18n": "job.prepare_title" }),
      ui.prepText,
      ui.prepChecks,
      el("div", { class: "buttons" }, ui.prepConfirm, prepCancel),
    );
    ui.prepBox.hidden = true;
    ui.reasons = el("div", { class: "file-status", id: "cut-reasons" });
    ui.jobName = el("div", { id: "job-name" });
    ui.progress = el("progress", { id: "job-progress", max: "100", value: "0" });
    ui.percent = el("span", { id: "job-percent", class: "job-percent" });
    ui.remaining = el("div", { id: "job-remaining", class: "file-hint" });
    ui.remaining.hidden = true;
    ui.stopHint = el("p", { class: "file-hint", "data-i18n": "job.stop_only_hint" });
    ui.progressBox = el("fieldset", { id: "cut-progress" },
      el("legend", { "data-i18n": "job.progress_title" }),
      ui.jobName,
      el("div", { class: "job-progress-row" }, ui.progress, ui.percent),
      ui.remaining,
      ui.stopHint,
    );
    ui.progressBox.hidden = true;
    ui.status = el("div", { class: "file-status", id: "cut-status", role: "status" });
    root.replaceChildren(
      el("div", { class: "buttons cut-start" }, ui.start),
      ui.prepBox,
      ui.reasons,
      ui.progressBox,
      ui.status,
    );
  }

  document.addEventListener("DOMContentLoaded", () => {
    const root = document.getElementById("cut-root");
    if (!root) return;
    build(root);
    seizu.on("job.progress", (payload) => {
      if (payload && typeof payload.percent === "number") {
        job.percent = payload.percent;
        if (payload.percent < 100) job.fresh = true;
      }
      if (payload && typeof payload.remaining_min === "number") job.remaining = payload.remaining_min;
      render();
    });
    seizu.on("job.finished", (payload) => onEnd(tk("job.finished"), payload));
    seizu.on("job.aborted", (payload) => onEnd(tk("job.aborted"), payload));
    seizu.on("job.position_unknown", (payload) => onEnd(tk("job.position_unknown"), payload));
    seizu.onState(render);
    document.addEventListener("seizu:preview", render);
    seizu.onLanguage(() => { i18n.apply(root); render(); });
    render();
  });
})();
