// Safety notices (spec 15.1, 15.2): short notice band next to the emergency stop during a job, red band
// on connection loss, hint "reference not proven", dialog when closing during a job and the
// debug buttons of the simulator (only with --simulate).
// The emergency stop itself is switched by app.js: only usable with stop_enabled, otherwise greyed out, during a job
// without a connection with the hint safety.stop_unavailable.
// Provides: seizu.refreshWhile(promise) reloads the state every second while promise is running
// (job start with upload and waiting for acceptance), so that the emergency stop becomes usable at once.
(function () {
  "use strict";

  const REFRESH_MS = 1000;
  const ui = {};
  let closeDialog = null;   // control of the open closing dialog or null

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

  async function refreshWhile(promise) {
    const timer = setInterval(() => {
      seizu.refresh().catch((err) => console.warn(err));
    }, REFRESH_MS);
    try {
      return await promise;
    } finally {
      clearInterval(timer);
    }
  }

  // Bands

  function render() {
    const s = seizu.state;
    const running = !!(s && s.job_active);
    const lost = !!(s && s.connection_lost);
    ui.lost.hidden = !lost;
    ui.unverified.hidden = !(s && s.reference_unverified);
    ui.notice.hidden = !running;
    if (running) {
      const unavailable = !s.stop_enabled;
      ui.notice.textContent = t(unavailable ? tk("safety.stop_unavailable") : tk("safety.job_notice"));
      ui.notice.classList.toggle("bad", unavailable);
    }
    if (ui.sim) ui.sim.hidden = !(s && s.simulate);
    if (closeDialog && closeDialog.open) updateCloseDialog();
  }

  // Closing during a job (dead man stage 1)

  // "Cancel job and quit" is only locked while a job is running and the emergency stop has no effect
  // without a connection (stop_enabled is false during a job exactly then). If the job has ended in the meantime,
  // the button only quits (confirm_close then sends no command).
  function stopUsable(fallback) {
    const s = seizu.state;
    if (!s) return fallback;
    return !s.job_active || !!s.stop_enabled;
  }

  function updateCloseDialog() {
    const usable = stopUsable(false);
    closeDialog.setButton("abort", { disabled: !usable, titleKey: usable ? null : tk("safety.stop_unavailable") });
  }

  async function onCloseConfirm(payload) {
    // Another attempt to close while the dialog is open does not open a second dialog.
    if (closeDialog && closeDialog.open) {
      updateCloseDialog();
      return;
    }
    // app.js takes stop_enabled from the event into seizu.state, the state is reloaded afterwards.
    // At the event the job is surely running, stop_enabled from the event is decisive.
    const usable = !!(payload && payload.stop_enabled);
    let mine = null;
    const choice = await seizu.dialog({
      textKey: tk("close.confirm"),
      // Hint for "Quit, job keeps running" (spec 15.2)
      notes: [{ key: tk("close.keep_running_notice") }],
      buttons: [
        { key: tk("close.abort_and_quit"), value: "abort", danger: true, disabled: !usable,
          titleKey: usable ? null : tk("safety.stop_unavailable"), disabledHintKey: tk("safety.stop_unavailable") },
        { key: tk("close.quit_keep_running"), value: "keep" },
        { key: tk("close.cancel"), value: "cancel", primary: true },
      ],
      focusValue: "cancel",
      // An error (for example stop without a connection) stays in the open dialog.
      onChoose: (value) => seizu.call("confirm_close", value),
      onOpen: (control) => { mine = control; closeDialog = control; },
    });
    if (closeDialog === mine) closeDialog = null;
    if (choice === null) seizu.call("confirm_close", "cancel").catch((err) => console.warn(err));
  }

  // Debug buttons of the simulator

  async function simCall(method) {
    try {
      await seizu.call(method);
    } catch (err) {
      seizu.showError(err);
    }
    await seizu.refresh().catch((err) => console.warn(err));
  }

  function buildSim(root) {
    const drop = el("button", { type: "button", id: "sim-drop", "data-i18n": "sim.drop_connection" });
    const restore = el("button", { type: "button", id: "sim-restore", "data-i18n": "sim.restore_connection" });
    drop.addEventListener("click", () => simCall("sim_drop_connection"));
    restore.addEventListener("click", () => simCall("sim_restore_connection"));
    ui.sim = el("fieldset", { id: "sim-debug", class: "sim-debug" },
      el("legend", { "data-i18n": "sim.title" }),
      el("p", { class: "file-hint", "data-i18n": "sim.hint" }),
      el("div", { class: "buttons" }, drop, restore),
    );
    ui.sim.hidden = true;
    root.replaceChildren(ui.sim);
  }

  seizu.refreshWhile = refreshWhile;

  document.addEventListener("DOMContentLoaded", () => {
    ui.lost = document.getElementById("lost-bar");
    ui.unverified = document.getElementById("unverified-bar");
    ui.notice = document.getElementById("job-notice");
    const simRoot = document.getElementById("sim-root");
    if (simRoot) buildSim(simRoot);
    seizu.onState(render);
    seizu.onLanguage(() => { if (simRoot) i18n.apply(simRoot); render(); });
    seizu.on("close.confirm", onCloseConfirm);
    seizu.on("safety.connection_restored", () => seizu.showInfo(tk("safety.connection_restored")));
    seizu.on("job.position_unknown", () => seizu.showError(tk("job.position_unknown")));
    render();
  });
})();
