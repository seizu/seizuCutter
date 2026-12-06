// Box "Move" in the tab Calibration, built as on the phone page (29.11.2026): position, step size
// (one for X, Y and Z, since 30.11.2026), cross X/Y with "Knife up"/"Knife down" next to it, below it in the
// steps z.jog_to_contact, offset.jog_to_mark and of "Determine limits" "Done" (there "Take ...") and
// "Cancel" of the assistant (without buttons up there),
// then "Free the knife", "Free the knife and park" and "Maintenance height". Homing starts in the box
// "Calibration" (calibration.js).
// Locks (spec 8, rules in locks.js): without a connection everything is locked. Position unknown: only free the knife (while lift_available) and homing.
// Reference valid, position unknown: also free the knife and park. During a job everything is locked,
// in the step z.jog_to_contact only the Z buttons are free.
// Z grows with the distance from bed to blade: "Knife up" is +Z, "Knife down" is -Z.
// With the cutter removed (state.cutter_removed) the buttons are called "Bed down" (+Z) and "Bed up" (-Z).
(function () {
  "use strict";

  const STEPS = [10, 1, 0.1, 0.05];
  // In these steps "Done" and "Cancel" are here instead of in the assistant (30.11.2026).
  const JOG_STEPS = ["z.jog_to_contact", "offset.jog_to_mark", "limits.front_left", "limits.back_right"];

  const jog = { step: 1, busy: false };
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

  function fmt(value, digits) {
    return Number(value).toFixed(digits);
  }

  // Which buttons are free (locks.js), with the procedure shown in the assistant.
  function locks(s) {
    const cal = seizu.cal ? { stepKey: seizu.cal.stepKey, active: seizu.cal.active } : { stepKey: null, active: false };
    return seizuLocks(s, cal);
  }

  async function move(method, ...args) {
    if (jog.busy) return;   // no backlog of clicks
    jog.busy = true;
    try {
      try {
        await seizu.call(method, ...args);
      } catch (err) {
        if (!err || err.key !== "offset.confirm_no_cutter") throw err;
        // Move into the safety band: only after the explicit confirmation "Cutter removed" and repeating once.
        const choice = await seizu.dialog({
          textKey: tk("offset.confirm_no_cutter"),
          buttons: [
            { key: tk("offset.no_cutter_yes"), value: "yes", danger: true },
            { key: tk("dialog.cancel"), value: null },
          ],
          focusValue: null,
        });
        if (choice === "yes") {
          await seizu.call("cal_offset_unlock_z");
          await seizu.call(method, ...args);
        }
      }
    } catch (err) {
      seizu.showError(err);
    } finally {
      jog.busy = false;
    }
    await seizu.refresh().catch((err) => console.warn(err));
  }

  function render() {
    if (!ui.root) return;
    const s = seizu.state;
    const l = locks(s);
    for (const b of ui.xyButtons) b.disabled = !l.xy;
    for (const b of ui.zButtons) b.disabled = !l.z;
    // With the cutter removed Z moves the bed: +Z means bed down, -Z bed up.
    const removed = !!(s && s.cutter_removed);
    ui.zUp.dataset.i18n = removed ? "jog.bed_down" : "jog.knife_up";
    ui.zUp.textContent = t(ui.zUp.dataset.i18n);
    ui.zDown.dataset.i18n = removed ? "jog.bed_up" : "jog.knife_down";
    ui.zDown.textContent = t(ui.zDown.dataset.i18n);
    for (const r of ui.stepRadios) r.disabled = !l.xy && !l.z;
    ui.lift.disabled = !l.lift;
    ui.lift.title = l.liftExhausted ? t("motion.lift_exhausted") : "";
    // During the offset measurement without cutter parking is locked (locks.js).
    ui.park.disabled = !l.park;
    ui.park.title = l.parkNoCutter ? t("jog.park_locked_no_cutter") : "";
    ui.maint.disabled = !l.maint;
    // End of the steps z.jog_to_contact and offset.jog_to_mark, same rules as in the assistant.
    const c = seizu.cal;
    const inStep = !!c && JOG_STEPS.includes(c.stepKey);
    ui.flowButtons.hidden = !inStep;
    if (inStep) {
      const job = !!(s && s.job_active);
      ui.finish.textContent = t(c.finishLabel || "cal.finish");
      ui.finish.disabled = c.busy || job || l.offline;
      ui.finish.title = l.offline && !job ? t("printer.not_connected") : "";
      ui.cancel.disabled = c.busy || job;
    }

    // Hints in the same order as on the phone page.
    const hints = [];
    if (l.offline) hints.push(el("div", { class: "warning", text: t("printer.not_connected") }));
    if (s && s.job_active) hints.push(el("div", { text: t("motion.job_active") }));
    if (s && l.liftExhausted && !s.job_active) hints.push(el("div", { class: "warning", text: t("motion.lift_exhausted") }));
    if (s && s.position_state === "unknown" && !l.liftExhausted && s.lift_budget !== null && s.lift_budget !== undefined) {
      hints.push(el("div", { text: t("jog.lift_budget", { mm: fmt(s.lift_budget, 1) }) }));
    }
    if (l.zOnly) hints.push(el("div", { text: t("remote.z_only") }));
    ui.hints.replaceChildren(...hints);

    let text;
    if (!s) text = "";
    else if (s.position_state === "known" && s.position) {
      const [x, y, z] = s.position;
      text = t("jog.position", { x: fmt(x, 2), y: fmt(y, 2), z: fmt(z, 2) });
    } else text = t("motion.position_unknown");   // as on the phone page
    ui.position.textContent = text;
  }

  // Step size as a row of buttons as on the phone page (radio buttons behind areas).
  function stepGroup(name, steps, current, onChange) {
    const radios = [];
    const group = el("div", { class: "steps", role: "radiogroup" });
    for (const step of steps) {
      const input = el("input", { type: "radio", name, value: String(step) });
      input.checked = step === current;
      input.addEventListener("change", () => { if (input.checked) onChange(step); });
      radios.push(input);
      group.append(el("label", { class: "step" }, input, el("span", { text: String(step).replace(".", ",") + " mm" })));
    }
    return { group, radios };
  }

  function button(id, text, i18nKey, cls) {
    const attrs = { type: "button", id };
    if (i18nKey) attrs["data-i18n"] = i18nKey;
    else attrs.text = text;
    if (cls) attrs.class = cls;
    return el("button", attrs);
  }

  function build(root) {
    ui.root = root;
    ui.position = el("div", { class: "jog-position", id: "jog-position" });

    const steps = stepGroup("jog-step", STEPS, jog.step, (v) => { jog.step = v; });
    ui.stepRadios = steps.radios;

    const xMinus = button("jog-x-minus", "X-", null, "jog-btn");
    const xPlus = button("jog-x-plus", "X+", null, "jog-btn");
    const yMinus = button("jog-y-minus", "Y-", null, "jog-btn");
    const yPlus = button("jog-y-plus", "Y+", null, "jog-btn");
    xMinus.addEventListener("click", () => move("jog", "x", -jog.step));
    xPlus.addEventListener("click", () => move("jog", "x", jog.step));
    yMinus.addEventListener("click", () => move("jog", "y", -jog.step));
    yPlus.addEventListener("click", () => move("jog", "y", jog.step));
    ui.xyButtons = [xMinus, xPlus, yMinus, yPlus];
    // Y grows towards the back, so Y+ is at the top.
    const pad = el("div", { class: "pad" },
      el("span"), yPlus, el("span"),
      xMinus, el("span", { class: "pad-center", text: "XY" }), xPlus,
      el("span"), yMinus, el("span"),
    );

    const zUp = button("jog-z-up", "", tk("jog.knife_up"), "jog-btn z-btn");
    const zDown = button("jog-z-down", "", tk("jog.knife_down"), "jog-btn z-btn");
    zUp.addEventListener("click", () => move("jog", "z", jog.step));
    zDown.addEventListener("click", () => move("jog", "z", -jog.step));
    ui.zUp = zUp;
    ui.zDown = zDown;
    ui.zButtons = [zUp, zDown];

    ui.lift = button("jog-lift", "", tk("jog.free_knife"));
    ui.park = button("jog-park", "", tk("jog.free_and_park"));
    ui.maint = button("jog-maint", "", tk("jog.maintenance"));
    ui.lift.addEventListener("click", () => move("lift"));
    ui.park.addEventListener("click", () => move("park"));
    ui.maint.addEventListener("click", () => move("goto_maintenance"));

    ui.finish = button("jog-finish", "", tk("cal.finish"), "primary");
    ui.cancel = button("jog-cancel", "", tk("cal.cancel"));
    ui.finish.addEventListener("click", () => { if (seizu.cal) seizu.cal.act("finish"); });
    ui.cancel.addEventListener("click", () => { if (seizu.cal) seizu.cal.cancel(); });
    ui.flowButtons = el("div", { class: "buttons", id: "jog-flow-buttons", hidden: "" }, ui.finish, ui.cancel);

    ui.hints = el("div", { class: "cal-hints", id: "jog-hints" });

    root.replaceChildren(el("section", { class: "cal-box jog", id: "jog" },
      el("h2", { class: "cal-box-title", "data-i18n": "jog.title" }),
      ui.position,
      el("div", { class: "steps-label", "data-i18n": "remote.step" }),
      steps.group,
      el("div", { class: "jog-grid" }, pad, el("div", { class: "zcol" }, zUp, zDown)),
      ui.flowButtons,
      el("div", { class: "buttons column" }, ui.lift, ui.park, ui.maint),
      ui.hints,
    ));
  }

  document.addEventListener("DOMContentLoaded", () => {
    const root = document.getElementById("jog-root");
    if (!root) return;
    build(root);
    seizu.onState(render);
    seizu.onLanguage(() => { i18n.apply(root); render(); });
    document.addEventListener("seizu:cal", render);
    render();
  });
})();
