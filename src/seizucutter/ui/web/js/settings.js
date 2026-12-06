// Tab Settings: language, printer profiles and material profiles.
(function () {
  "use strict";

  // Number fields of a printer profile with default values. The server knows the same limits (save_printer).
  const SETTING_NUMBERS = [
    { name: "maintenance_z", label: tk("settings.maintenance_z"), hint: tk("settings.maintenance_z_hint"), value: 200 },
    { name: "travel_lift", label: tk("settings.travel_lift"), hint: tk("settings.travel_lift_hint"), min: 0, max: 20, positive: true, value: 3 },
    { name: "limit_margin", label: tk("settings.limit_margin"), hint: tk("settings.limit_margin_hint"), min: 0, max: 20, value: 2 },
    { name: "knife_below_nozzle", label: tk("settings.knife_below_nozzle"), hint: tk("settings.knife_below_nozzle_hint"), min: 0, positive: true, value: 40 },
    { name: "spring_travel", label: tk("settings.spring_travel"), hint: tk("settings.spring_travel_hint"), min: 0, positive: true, value: 10 },
    { name: "spring_reserve", label: tk("settings.spring_reserve"), hint: tk("settings.spring_reserve_hint"), min: 0, positive: true, value: 2 },
  ];

  // Hard limits X/Y in the printer profile (01.12.2026), order as hard_xy: left, front, right, back.
  // Empty in the profile means: default of the model (state.hard_xy_by_model). The server checks the same rules.
  const HARD_FIELDS = [
    { name: "hard_left", label: tk("settings.hard_left") },
    { name: "hard_front", label: tk("settings.hard_front") },
    { name: "hard_right", label: tk("settings.hard_right") },
    { name: "hard_back", label: tk("settings.hard_back") },
  ];

  // Short model names for the hints, the id A1M is the A1 mini (04.12.2026).
  const MODEL_NAMES = { A1M: "A1 mini" };

  function modelName(model) {
    return MODEL_NAMES[model] || model;
  }

  // Park position X/Y in the printer profile (04.12.2026), order as park_xy.
  const PARK_FIELDS = ["park_x", "park_y"];

  // Fields of a material profile (spec 10). integer: whole number. choices: selection list.
  const MATERIAL_FIELDS = [
    { name: "name", label: tk("material.name"), text: true, value: "" },
    { name: "cut_speed", label: tk("material.cut_speed"), unit: "mm/min", positive: true, value: 1200 },
    { name: "travel_speed", label: tk("material.travel_speed"), unit: "mm/min", positive: true, value: 6000 },
    { name: "plunge_speed", label: tk("material.plunge_speed"), unit: "mm/min", positive: true, value: 300 },
    { name: "z_correction", label: tk("material.z_correction"), unit: "mm", hint: tk("material.z_correction_hint"), value: 0 },
    { name: "preload", label: tk("material.preload"), unit: "mm", hint: tk("material.preload_hint"), value: 1 },
    { name: "passes", label: tk("material.passes"), integer: true, min: 1, value: 1 },
    { name: "z_step_per_pass", label: tk("material.z_step_per_pass"), unit: "mm", value: 0 },
    { name: "overcut", label: tk("material.overcut"), unit: "mm", value: 1 },
    { name: "drag_offset", label: tk("material.drag_offset"), unit: "mm", value: 0.25 },
    { name: "corner_angle_deg", label: tk("material.corner_angle_deg"), unit: "°", value: 30 },
    // How sharp corners are cut (05.12.2026), see MaterialProfile.corner_mode.
    { name: "corner_mode", label: tk("material.corner_mode"), hint: tk("material.corner_mode_hint"), value: "C",
      choices: [
        { value: "A", label: tk("material.corner_mode_a") },
        { value: "B", label: tk("material.corner_mode_b") },
        { value: "C", label: tk("material.corner_mode_c") },
      ] },
    { name: "swivel_lift", label: tk("material.swivel_lift"), unit: "mm", hint: tk("material.swivel_lift_hint"), positive: true, value: 0.8 },
    { name: "corner_overcut", label: tk("material.corner_overcut"), unit: "mm", hint: tk("material.corner_overcut_hint"), min: 0, value: 0.2 },
    { name: "corner_extension", label: tk("material.corner_extension"), unit: "mm", hint: tk("material.corner_extension_hint"), min: 0, value: 0.5 },
    { name: "inner_extension", label: tk("material.inner_extension"), unit: "mm", hint: tk("material.inner_extension_hint"), min: 0, value: 0.5 },
  ];

  const general = {};
  // current: id of the profile in the form (the active profile).
  const pr = { inputs: {}, filled: false, current: null, saving: false, formDirty: false };
  const mat = { inputs: {}, current: null };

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

  function row(labelKey, input, unit, hintKey) {
    const label = el("label", { class: "field" });
    label.append(el("span", { class: "label", "data-i18n": labelKey }), input);
    if (unit) label.append(el("span", { class: "unit", text: unit }));
    if (hintKey) label.append(el("span", { class: "hint", "data-i18n": hintKey }));
    return label;
  }

  function numberInput(spec) {
    const input = el("input", { type: "number", step: spec.integer ? "1" : "any", name: spec.name, required: "" });
    if (spec.min !== undefined) input.min = String(spec.min);
    if (spec.max !== undefined) input.max = String(spec.max);
    return input;
  }

  function formError(node, key) {
    node.dataset.key = key || "";
    node.textContent = key ? t(key) : "";
    node.hidden = !key;
  }

  function refreshFormErrors() {
    for (const node of document.querySelectorAll(".form-error")) {
      if (node.dataset.key) node.textContent = t(node.dataset.key);
    }
  }

  // Refill the selection list, the active profile is selected.
  function renderList(select, items, activeValue) {
    select.replaceChildren(...items.map((item) => el("option", { value: item.value, text: item.label })));
    select.value = activeValue;
  }

  // Dialog "Save As": asks for the name of the new profile, prefilled with profile.copy_name ("<name> (copy)" in English).
  // check(name) checks and saves if needed, a thrown error { key } stays visible in the dialog.
  // Returns the name or null on cancel.
  async function askNewName(current, check) {
    let chosen = null;
    const result = await seizu.dialog({
      textKey: tk("profile.save_as_title"),
      input: { value: t("profile.copy_name", { name: current }) },
      buttons: [
        { key: tk("profile.save_as_confirm"), value: "save", primary: true },
        { key: tk("dialog.cancel"), value: null },
      ],
      onChoose: async (value, text) => {
        const name = (text || "").trim();
        if (name === "") throw { key: "profile.name_missing" };
        await check(name);
        chosen = name;
      },
    });
    return result === null ? null : chosen;
  }

  // Delete with a second click: the first click turns the button into a question, without a second click
  // nothing happens after 4 seconds.
  function deleteGuard(button, labelKey, confirmKey) {
    let timer = null;
    let armed = false;
    function disarm() {
      clearTimeout(timer);
      armed = false;
      button.textContent = t(labelKey);
      button.dataset.i18n = labelKey;
    }
    return {
      disarm,
      // true if this click was the second one and deleting is allowed.
      confirm() {
        if (armed) {
          disarm();
          return true;
        }
        armed = true;
        button.dataset.i18n = confirmKey;
        button.textContent = t(confirmKey);
        timer = setTimeout(disarm, 4000);
        return false;
      },
    };
  }

  // General (version, language)

  function buildGeneral(root) {
    // Version from get_state (seizucutter.__version__), see onState.
    general.version = el("span", { class: "version-value" });
    general.language = el("select", { name: "language" });
    // Options come from get_state (folder i18n), see onState.
    general.language.addEventListener("change", async () => {
      try {
        await seizu.setLanguage(general.language.value);
      } catch (err) {
        general.language.value = i18n.lang;
        seizu.showError(err);
      }
    });
    root.append(el("fieldset", {},
      el("legend", { "data-i18n": "settings.general" }),
      row(tk("settings.version"), general.version),
      row(tk("settings.language"), general.language),
    ));
  }

  // Printer profiles

  // Same order as for the material profiles: title, selection list, buttons Save/Save As/Delete, form.
  function buildPrinters(root) {
    // Fixed folders per model (03.12.2026, A1 and A1 mini since 04.12.2026): the model at the top, below it only its profiles.
    pr.series = el("select", { id: "printer-series", class: "printer-select", "data-i18n-title": "settings.model" });
    pr.series.append(
      el("option", { value: "X1", "data-i18n": "settings.model_x1" }),
      el("option", { value: "P1", "data-i18n": "settings.model_p1" }),
      el("option", { value: "A1", "data-i18n": "settings.model_a1" }),
      el("option", { value: "A1M", "data-i18n": "settings.model_a1m" }),
    );
    pr.series.addEventListener("change", onPickSeries);
    pr.select = el("select", { id: "printer-select", class: "printer-select", "data-i18n-title": "printer.title" });
    pr.select.addEventListener("change", () => {
      if (pr.select.value !== "") onPickPrinter(pr.select.value);
    });
    pr.inputs.name = el("input", { type: "text", name: "name", autocomplete: "off" });
    pr.inputs.host = el("input", { type: "text", name: "host", autocomplete: "off", spellcheck: "false" });
    pr.inputs.serial = el("input", { type: "text", name: "serial", autocomplete: "off", spellcheck: "false" });
    pr.inputs.access_code = el("input", { type: "password", name: "access_code", autocomplete: "off" });
    // Name and connection only apply with "Save" (03.12.2026). There is no model field any more:
    // the profile belongs to its folder for good.
    for (const key of ["name", "host", "serial", "access_code"]) pr.inputs[key].addEventListener("input", updateDirty);
    const printer = el("fieldset", {}, el("legend", { "data-i18n": "settings.printer" }),
      row(tk("settings.host"), pr.inputs.host),
      row(tk("settings.serial"), pr.inputs.serial),
      row(tk("settings.access_code"), pr.inputs.access_code),
    );
    const machine = el("fieldset", {}, el("legend", { "data-i18n": "settings.machine" }));
    for (const spec of SETTING_NUMBERS) {
      pr.inputs[spec.name] = numberInput(spec);
      // Apply at once when leaving the field or with Enter, saving happens only with "Save".
      pr.inputs[spec.name].addEventListener("change", () => applyNumber(spec.name));
      machine.append(row(spec.label, pr.inputs[spec.name], "mm", spec.hint));
    }
    pr.inputs.maintenance_z.step = "1";
    pr.inputs.keep_awake = el("input", { type: "checkbox", name: "keep_awake" });
    pr.inputs.keep_awake.addEventListener("change", onKeepAwake);
    machine.append(row(tk("settings.keep_awake"), pr.inputs.keep_awake, null, tk("settings.keep_awake_hint")));
    // Release after the hardware test (04.12.2026), only for models that are locked by default.
    pr.inputs.hardware_released = el("input", { type: "checkbox", name: "hardware_released" });
    pr.inputs.hardware_released.addEventListener("change", onRelease);
    pr.releaseRow = row(tk("settings.release"), pr.inputs.hardware_released, null, tk("settings.release_hint"));
    machine.append(pr.releaseRow);
    const hard = el("fieldset", { id: "hard-limits" }, el("legend", { "data-i18n": "settings.hard_title" }));
    for (const spec of HARD_FIELDS) {
      pr.inputs[spec.name] = numberInput({ name: spec.name, min: 0 });
      pr.inputs[spec.name].addEventListener("change", applyHard);
      hard.append(row(spec.label, pr.inputs[spec.name], "mm"));
    }
    // Own hard Z limit (04.12.2026), empty in the profile means: default of the model.
    pr.inputs.hard_top = numberInput({ name: "hard_top", min: 0 });
    pr.inputs.hard_top.addEventListener("change", applyHard);
    hard.append(row(tk("settings.hard_top"), pr.inputs.hard_top, "mm"));
    pr.hardHint = el("p", { class: "hint", id: "hard-hint" });
    pr.hardDefault = el("button", { type: "button", id: "hard-default", "data-i18n": "settings.hard_default" });
    pr.hardDefault.addEventListener("click", () => { fillHard(null, null); applyHard(); });
    hard.append(pr.hardHint, el("div", { class: "buttons" }, pr.hardDefault));
    // Own park position (04.12.2026), within the hard limits.
    for (const name of PARK_FIELDS) {
      pr.inputs[name] = numberInput({ name, min: 0 });
      pr.inputs[name].addEventListener("change", applyPark);
      hard.append(row(tk(`settings.${name}`), pr.inputs[name], "mm"));
    }
    pr.parkHint = el("p", { class: "hint", id: "park-hint" });
    hard.append(pr.parkHint);

    pr.error = el("div", { class: "form-error", role: "alert", hidden: "" });
    pr.save = el("button", { type: "button", "data-i18n": "printer.save" });
    pr.remove = el("button", { type: "button", class: "danger", "data-i18n": "printer.delete" });
    pr.saveAs = el("button", { type: "button", "data-i18n": "printer.save_as" });
    pr.guard = deleteGuard(pr.remove, tk("printer.delete"), tk("printer.delete_confirm"));
    // Only visible while something is not saved; "Save" is highlighted then (answer b, 03.12.2026).
    pr.discard = el("button", { type: "button", id: "printer-discard", "data-i18n": "settings.discard", hidden: "" });
    pr.discard.addEventListener("click", onDiscard);
    pr.save.id = "printer-save";
    pr.save.addEventListener("click", () => savePrinter(false));
    pr.remove.addEventListener("click", onDeletePrinter);
    pr.saveAs.addEventListener("click", () => { pr.guard.disarm(); savePrinter(true); });
    const formNode = el("form", { id: "printer-form", novalidate: "" },
      row(tk("printer.name"), pr.inputs.name), printer, machine, hard);
    // Enter in the form saves as well.
    formNode.addEventListener("submit", (event) => { event.preventDefault(); savePrinter(false); });
    root.append(
      el("h2", { "data-i18n": "printer.title" }),
      el("div", { class: "printer-pick" }, pr.series, pr.select),
      el("div", { class: "buttons printer-buttons" }, pr.save, pr.saveAs, pr.remove, pr.discard),
      pr.error,
      formNode,
    );
  }

  // The hard Z limit: the own value in the form, otherwise the default of the selected model.
  function zMax() {
    const top = pr.inputs.hard_top ? readNumber("hard_top") : NaN;
    if (pr.inputs.hard_top && pr.inputs.hard_top.value.trim() !== "" && Number.isFinite(top)) return top;
    return zMaxDefault();
  }

  function zMaxDefault() {
    const s = seizu.state;
    if (!s) return 200;
    const byModel = s.z_max_by_model || {};
    return byModel[currentModel()] ?? s.profile.z_max;
  }

  // Lowest allowed maintenance height of the selected model (A1 mini 120, otherwise 200).
  function zMin() {
    const s = seizu.state;
    const byModel = (s && s.maint_min_by_model) || {};
    return byModel[currentModel()] ?? 200;
  }

  function updateMaintenanceLimit() {
    const input = pr.inputs.maintenance_z;
    const min = zMin();
    const max = zMax();
    input.min = String(min);
    input.max = String(max);
    if (Number(input.value) > max) input.value = String(max);
    input.title = t("settings.maintenance_range", { min, max });
  }

  // Default of the hard limits and bed size of the model from get_state.
  function hardDefaults(model) {
    const s = seizu.state;
    return (s && s.hard_xy_by_model && s.hard_xy_by_model[model]) || null;
  }

  function bedOf(model) {
    const s = seizu.state;
    return (s && s.bed_by_model && s.bed_by_model[model]) || [256, 256];
  }

  // Fills the four fields and the Z limit, null: default of the selected model.
  function fillHard(values, top) {
    const model = currentModel();
    const v = values || hardDefaults(model);
    HARD_FIELDS.forEach((spec, i) => { pr.inputs[spec.name].value = v ? String(v[i]) : ""; });
    pr.inputs.hard_top.value = String(top ?? zMaxDefault());
    updateHardHint();
  }

  function updateHardHint() {
    const model = currentModel();
    const d = hardDefaults(model);
    const bed = bedOf(model);
    HARD_FIELDS.forEach((spec, i) => { pr.inputs[spec.name].max = String(bed[i % 2]); });
    pr.inputs.hard_top.max = String(bedTravel(model));
    pr.hardHint.textContent = d
      ? t("settings.hard_hint", { model: modelName(model), left: d[0], front: d[1], right: d[2], back: d[3], top: zMaxDefault() })
      : "";
    const p = parkDefault(model);
    pr.parkHint.textContent = p ? t("settings.park_hint", { model: modelName(model), x: p[0], y: p[1] }) : "";
  }

  function bedTravel(model) {
    const s = seizu.state;
    return (s && s.bed_travel_by_model && s.bed_travel_by_model[model]) || 256;
  }

  function parkDefault(model) {
    const s = seizu.state;
    return (s && s.park_by_model && s.park_by_model[model]) || null;
  }

  // Fills the park position, null: default of the selected model.
  function fillPark(values) {
    const v = values || parkDefault(currentModel());
    PARK_FIELDS.forEach((name, i) => { pr.inputs[name].value = v ? String(v[i]) : ""; });
  }

  function readPark() {
    return PARK_FIELDS.map((name) => readNumber(name));
  }

  // Locked models (X1, A1, A1 mini) show the release, the P1 is released by default (answer 5a).
  function updateRelease(live) {
    const s = seizu.state;
    const pending = !!(s && s.pending_by_model && s.pending_by_model[currentModel()]);
    pr.releaseRow.hidden = !pending;
    pr.inputs.hardware_released.checked = pending && !!(live && live.hardware_released);
  }

  function readHard() {
    return HARD_FIELDS.map((spec) => readNumber(spec.name));
  }

  function sameValues(a, b) {
    return !!a && !!b && a.length === b.length && a.every((v, i) => Number(v) === Number(b[i]));
  }

  function printerById(s, id) {
    return s.printers.find((p) => p.id === id) || null;
  }

  // Model of the profile in the form (folder), otherwise of the active one.
  function currentModel() {
    const s = seizu.state;
    const own = s ? printerById(s, pr.current) : null;
    return own ? own.model : (s && s.profile ? s.profile.model : "P1");
  }

  // Folder of the active profile, below it only its profiles.
  function renderPrinterList(s) {
    const active = printerById(s, s.active_printer);
    const model = active ? active.model : "P1";
    pr.series.value = model;
    const items = s.printers.filter((p) => p.model === model).map((p) => ({ value: p.id, label: p.name }));
    renderList(pr.select, items, s.active_printer);
  }

  // Fills the form with a profile from get_state, null yields a new profile with default values.
  function fillPrinter(profile) {
    pr.current = profile ? profile.id : null;
    pr.inputs.name.value = profile ? profile.name : "";
    pr.inputs.host.value = profile ? profile.host : "";
    pr.inputs.serial.value = profile ? profile.serial : "";
    // The field stays empty, the mask is only the placeholder. Empty means: code unchanged.
    pr.inputs.access_code.value = "";
    pr.inputs.access_code.placeholder = profile ? profile.access_code : "";
    // For the active profile the form shows the effective values, even if they are not saved yet.
    const s = seizu.state;
    const live = profile && s && s.active_printer === profile.id && s.printer_live ? s.printer_live : profile;
    for (const spec of SETTING_NUMBERS) pr.inputs[spec.name].value = String(live ? live[spec.name] : spec.value);
    if (!live) {
      const defaults = (s && s.maint_default_by_model) || {};
      pr.inputs.maintenance_z.value = String(defaults[currentModel()] ?? 200);
    }
    pr.inputs.keep_awake.checked = !!(live && live.keep_awake);
    fillHard(live && live.hard_xy ? live.hard_xy : null, live ? live.hard_z : null);
    fillPark(live && live.park_xy ? live.park_xy : null);
    updateRelease(live);
    updateMaintenanceLimit();
    markInvalid(null);
    formError(pr.error, null);
    if (s) renderPrinterList(s);
    updateDirty();
  }

  // Unsaved: effective values differ from the saved profile (server, printer_unsaved) or a field
  // that only applies with "Save" was changed. "Save" is highlighted then (03.12.2026).
  // Name and connection changed but not saved yet (only apply with "Save").
  function textDirty() {
    const s = seizu.state;
    const own = s ? printerById(s, pr.current) : null;
    if (!own) return false;
    return pr.inputs.name.value.trim() !== own.name.trim()
      || pr.inputs.host.value.trim() !== own.host
      || pr.inputs.serial.value.trim() !== own.serial
      || pr.inputs.access_code.value !== "";
  }

  function formDirty() {
    return textDirty();
  }

  // Select folder X or P: the last used profile becomes active, an empty folder gets "Profil 1"
  // (server select_model). Settle unsaved changes first as for a printer change.
  async function onPickSeries() {
    const s = seizu.state;
    const wanted = pr.series.value;
    if (!s || wanted === currentModel()) return;
    pr.guard.disarm();
    if (isDirty()) {
      const choice = await askUnsaved(tk("settings.unsaved_switch"));
      if (choice === null || (choice === "save" && !(await savePrinter(false)))) {
        renderPrinterList(seizu.state);
        return;
      }
    }
    try {
      await seizu.call("select_model", wanted);
      const state = await seizu.refresh();
      fillPrinter(printerById(state, state.active_printer));
    } catch (err) {
      renderPrinterList(seizu.state);
      formError(pr.error, err.key || "error.internal");
    }
  }

  function updateDirty() {
    const s = seizu.state;
    const form = formDirty();
    const live = !!(s && (s.printer_unsaved || []).length > 0);
    const dirty = form || live;
    pr.save.classList.toggle("unsaved", dirty);
    pr.save.title = dirty ? t("settings.unsaved_hint") : "";
    pr.discard.hidden = !dirty;
    if (form !== pr.formDirty) {
      pr.formDirty = form;
      seizu.call("set_form_dirty", form).catch((err) => console.warn(err));
    }
  }

  function isDirty() {
    const s = seizu.state;
    return formDirty() || !!(s && (s.printer_unsaved || []).length > 0);
  }

  // Invalid: field name. Like invalidField, only for a number field of the machine.
  function invalidNumber(name) {
    const spec = SETTING_NUMBERS.find((x) => x.name === name);
    const input = pr.inputs[name];
    const value = readNumber(name);
    if (input.value.trim() === "" || !Number.isFinite(value)) return true;
    if (name === "maintenance_z") return value < zMin() || value > zMax();
    if (spec.positive ? value <= 0 : value < 0) return true;
    if (spec.max !== undefined && value > spec.max) return true;
    if (name === "spring_reserve" || name === "spring_travel") {
      return readNumber("spring_reserve") >= readNumber("spring_travel");
    }
    return false;
  }

  // Apply a number field at once (answer 2a): an invalid value stays marked, the old one applies.
  async function applyNumber(name) {
    const s = seizu.state;
    if (!s || s.job_active || pr.current !== s.active_printer) return;
    if (invalidNumber(name)) {
      markInvalid(name);
      formError(pr.error, "settings.invalid");
      return;
    }
    try {
      await seizu.call("apply_printer_setting", name, readNumber(name));
      markInvalid(null);
      formError(pr.error, null);
    } catch (err) {
      markInvalid(name);
      formError(pr.error, err.key || "error.internal");
    }
    await seizu.refresh().catch((err) => console.warn(err));
    updateDirty();
  }

  function invalidHard() {
    const bed = bedOf(currentModel());
    const hard = readHard();
    for (let i = 0; i < HARD_FIELDS.length; i += 1) {
      const name = HARD_FIELDS[i].name;
      if (pr.inputs[name].value.trim() === "" || !Number.isFinite(hard[i])) return name;
      if (hard[i] < 0 || hard[i] > bed[i % 2]) return name;
    }
    if (hard[0] >= hard[2]) return "hard_left";
    if (hard[1] >= hard[3]) return "hard_front";
    return invalidTop();
  }

  // Z limit: from the lowest maintenance height to the Z travel of the model, not below the maintenance height.
  function invalidTop() {
    const top = readNumber("hard_top");
    if (pr.inputs.hard_top.value.trim() === "" || !Number.isFinite(top)) return "hard_top";
    if (top < zMin() || top > bedTravel(currentModel()) || top < readNumber("maintenance_z")) return "hard_top";
    return null;
  }

  // Park position within the hard limits in the form.
  function invalidPark() {
    const park = readPark();
    const hard = readHard();
    for (let i = 0; i < PARK_FIELDS.length; i += 1) {
      const name = PARK_FIELDS[i];
      if (pr.inputs[name].value.trim() === "" || !Number.isFinite(park[i])) return name;
      if (park[i] < hard[i] || park[i] > hard[i + 2]) return name;
    }
    return null;
  }

  function hardErrorKey(name) {
    if (name === "hard_top") return "settings.hard_z_invalid";
    if (name.startsWith("park_")) return "settings.park_invalid";
    return "settings.hard_invalid";
  }

  // Effective hard limits of the session (own values or default of the saved model).
  function liveHard() {
    const s = seizu.state;
    return s && s.profile ? s.profile.hard_xy : null;
  }

  function liveTop() {
    const s = seizu.state;
    return s && s.profile ? s.profile.z_max : null;
  }

  function livePark() {
    const s = seizu.state;
    return s && s.profile ? s.profile.park_xy : null;
  }

  // Apply hard limits at once, after the question (answer 3a).
  async function applyHard() {
    const s = seizu.state;
    if (!s || s.job_active || pr.current !== s.active_printer) return;
    const invalid = invalidHard();
    if (invalid) {
      markInvalid(invalid);
      formError(pr.error, hardErrorKey(invalid));
      return;
    }
    const values = readHard();
    const top = readNumber("hard_top");
    const hardChanged = !sameValues(values, liveHard());
    const topChanged = top !== liveTop();
    if (!hardChanged && !topChanged) {
      markInvalid(null);
      formError(pr.error, null);
      return;
    }
    const ok = await seizu.dialog({
      textKey: tk("settings.hard_confirm"),
      focusValue: null,
      buttons: [
        { key: tk("settings.hard_confirm_save"), value: "save", primary: true },
        { key: tk("dialog.cancel"), value: null },
      ],
    });
    if (ok !== "save") {
      fillHard(liveHard(), liveTop());
      return;
    }
    try {
      if (hardChanged) await seizu.call("apply_printer_setting", "hard_xy", values);
      if (topChanged) await seizu.call("apply_printer_setting", "hard_z", top);
      markInvalid(null);
      formError(pr.error, null);
    } catch (err) {
      formError(pr.error, err.key || "error.internal");
    }
    await seizu.refresh().catch((err) => console.warn(err));
    updateDirty();
  }

  // Apply the park position at once (04.12.2026), the server checks it against the hard limits.
  async function applyPark() {
    const s = seizu.state;
    if (!s || s.job_active || pr.current !== s.active_printer) return;
    const invalid = invalidPark();
    if (invalid) {
      markInvalid(invalid);
      formError(pr.error, "settings.park_invalid");
      return;
    }
    const values = readPark();
    if (sameValues(values, livePark())) return;
    try {
      await seizu.call("apply_printer_setting", "park_xy", values);
      markInvalid(null);
      formError(pr.error, null);
    } catch (err) {
      formError(pr.error, err.key || "error.internal");
    }
    await seizu.refresh().catch((err) => console.warn(err));
    updateDirty();
  }

  // Release after the hardware test (answer 1a, 04.12.2026): ticking only after the question, unticking
  // locks again at once. Takes effect at once, saved with "Save" (payload.hardware_released).
  async function onRelease() {
    const box = pr.inputs.hardware_released;
    const wanted = box.checked;
    const s = seizu.state;
    if (!s || s.job_active || pr.current !== s.active_printer) {
      box.checked = !wanted;
      return;
    }
    if (wanted) {
      const ok = await seizu.dialog({
        textKey: tk("settings.release_confirm"),
        focusValue: null,
        buttons: [
          { key: tk("settings.release_confirm_save"), value: "release", primary: true },
          { key: tk("dialog.cancel"), value: null },
        ],
      });
      if (ok !== "release") {
        box.checked = false;
        return;
      }
    }
    try {
      await seizu.call("apply_printer_setting", "hardware_released", wanted);
      formError(pr.error, null);
    } catch (err) {
      box.checked = !wanted;
      formError(pr.error, err.key || "error.internal");
    }
    await seizu.refresh().catch((err) => console.warn(err));
    updateDirty();
  }

  // Back to the saved state: effective values and form.
  async function onDiscard() {
    try {
      await seizu.call("discard_printer_changes");
      const state = await seizu.refresh();
      fillPrinter(printerById(state, state.active_printer));
    } catch (err) {
      formError(pr.error, err.key || "error.internal");
    }
  }

  // Unsaved changes before a printer change or quit: "save", "discard" or null (cancel).
  function askUnsaved(textKey) {
    return seizu.dialog({
      textKey,
      focusValue: null,
      buttons: [
        { key: tk("printer.save"), value: "save", primary: true },
        { key: tk("settings.unsaved_discard"), value: "discard" },
        { key: tk("dialog.cancel"), value: null },
      ],
    });
  }

  async function onCloseUnsaved() {
    const choice = await askUnsaved(tk("close.unsaved"));
    if (choice === null) return;
    if (choice === "save" && !(await savePrinter(false))) return;
    seizu.call("confirm_close", "keep").catch((err) => seizu.showError(err));
  }

  function markInvalid(name) {
    for (const [key, input] of Object.entries(pr.inputs)) input.classList.toggle("invalid", key === name);
  }

  function readNumber(name) {
    return Number(pr.inputs[name].value);
  }

  // Checks like the server and returns the first invalid field or null. With "Save As" the name comes
  // from the dialog, the name field does not count then.
  function invalidField(asNew) {
    if (!asNew && pr.inputs.name.value.trim() === "") return "name";
    for (const spec of SETTING_NUMBERS) {
      const input = pr.inputs[spec.name];
      const value = readNumber(spec.name);
      if (input.value.trim() === "" || !Number.isFinite(value)) return spec.name;
      if (spec.name === "maintenance_z") {
        if (value < zMin() || value > zMax()) return spec.name;
        continue;
      }
      if (spec.positive ? value <= 0 : value < 0) return spec.name;
      if (spec.max !== undefined && value > spec.max) return spec.name;
    }
    if (readNumber("spring_reserve") >= readNumber("spring_travel")) return "spring_reserve";
    const bed = bedOf(currentModel());
    const hard = readHard();
    for (let i = 0; i < HARD_FIELDS.length; i += 1) {
      const name = HARD_FIELDS[i].name;
      if (pr.inputs[name].value.trim() === "" || !Number.isFinite(hard[i])) return name;
      if (hard[i] < 0 || hard[i] > bed[i % 2]) return name;
    }
    if (hard[0] >= hard[2]) return "hard_left";
    if (hard[1] >= hard[3]) return "hard_front";
    return invalidTop() || invalidPark();
  }

  // Asks if needed (spec 4.3, 4.4). Returns { copy } or null on cancel.
  // existing: the profile that "Save" changes, null for "Save As"; active: the active profile.
  async function askBeforeSave(model, existing, active) {
    if (existing) {
      // Overwrite the own profile: only a model change needs a question.
      if (model === existing.model) return { copy: false };
      const choice = await seizu.dialog({
        textKey: tk("printer.model_changed"),
        buttons: [
          { key: tk("printer.model_changed_save"), value: "save", primary: true },
          { key: tk("dialog.cancel"), value: null },
        ],
      });
      return choice === null ? null : { copy: false };
    }
    // New profile (copy). Only with the same model as the active profile there is a calibration to take over.
    // Focus on Cancel: Enter takes over nothing, the choice must be explicit (spec addendum 8).
    if (!active || model !== active.model) return { copy: false };
    const choice = await seizu.dialog({
      textKey: tk("printer.copy_calibration"),
      params: { name: active.name },
      hintKey: tk("printer.copy_calibration_hint"),
      focusValue: null,
      buttons: [
        { key: tk("printer.copy_take"), value: "take", primary: true },
        { key: tk("printer.copy_without"), value: "without" },
        { key: tk("dialog.cancel"), value: null },
      ],
    });
    return choice === null ? null : { copy: choice === "take" };
  }

  async function savePrinter(asNew) {
    // As long as a dialog is open or saving is in progress, no second save starts.
    if (pr.saving) return false;
    pr.saving = true;
    try {
      return await savePrinterOnce(asNew);
    } finally {
      pr.saving = false;
    }
  }

  // "Save" changes the active profile, its name included. "Save As" creates a new profile,
  // the name comes from the dialog. A name that another profile already has is not sent.
  async function savePrinterOnce(asNew) {
    const invalid = invalidField(asNew);
    markInvalid(invalid);
    if (invalid) {
      const key = invalid === "name" ? "printer.invalid"
        : invalid.startsWith("hard_") || invalid.startsWith("park_") ? hardErrorKey(invalid) : "settings.invalid";
      formError(pr.error, key);
      return false;
    }
    const s = seizu.state;
    const own = printerById(s, pr.current);
    // Names are unique per folder (model).
    const model = currentModel();
    const taken = (name, exceptId) => s.printers.some((p) => p.model === model && p.name.trim() === name && p.id !== exceptId);
    let name = pr.inputs.name.value.trim();
    if (asNew) {
      name = await askNewName(own ? own.name : name, async (candidate) => {
        if (taken(candidate, null)) throw { key: "printer.name_exists" };
      });
      if (name === null) return false;
    } else if (taken(name, pr.current)) {
      markInvalid("name");
      formError(pr.error, "printer.name_exists");
      return false;
    }
    // Changed hard limits only after a question of our own (answer 4a, 01.12.2026). Compared with the effective
    // values (already applied at once and confirmed, 03.12.2026), for another model with its default.
    const sameModel = own && own.model === model;
    const before = sameModel ? (liveHard() || hardDefaults(model)) : hardDefaults(model);
    const topBefore = sameModel ? (liveTop() ?? zMaxDefault()) : zMaxDefault();
    if (!sameValues(readHard(), before) || readNumber("hard_top") !== topBefore) {
      const ok = await seizu.dialog({
        textKey: tk("settings.hard_confirm"),
        focusValue: null,
        buttons: [
          { key: tk("settings.hard_confirm_save"), value: "save", primary: true },
          { key: tk("dialog.cancel"), value: null },
        ],
      });
      if (ok !== "save") return false;
    }
    const decision = await askBeforeSave(model, asNew ? null : own, printerById(s, s.active_printer));
    if (decision === null) return false;
    const payload = { name, host: pr.inputs.host.value.trim(), serial: pr.inputs.serial.value.trim(), model };
    // Without input the access code stays unchanged (server: missing or equal to the masked value).
    if (pr.inputs.access_code.value !== "") payload.access_code = pr.inputs.access_code.value;
    for (const spec of SETTING_NUMBERS) payload[spec.name] = readNumber(spec.name);
    payload.keep_awake = pr.inputs.keep_awake.checked;
    payload.hard_xy = readHard();
    payload.hard_z = readNumber("hard_top");
    payload.park_xy = readPark();
    payload.hardware_released = !pr.releaseRow.hidden && pr.inputs.hardware_released.checked;
    try {
      const saved = await seizu.call("save_printer", payload, decision.copy, asNew);
      const state = await seizu.refresh();
      fillPrinter(printerById(state, saved.id) || saved);
      seizu.showInfo(tk("printer.saved"));
      return true;
    } catch (err) {
      formError(pr.error, err.key || "error.internal");
      return false;
    }
  }

  // The checkbox "Keep the printer's motors on" takes effect at once for this session,
  // it is saved only with "Save" (payload.keep_awake).
  async function onKeepAwake() {
    const box = pr.inputs.keep_awake;
    const wanted = box.checked;
    try {
      await seizu.call("set_keep_awake", wanted);
      await seizu.refresh();
    } catch (err) {
      box.checked = !wanted;
      seizu.showError(err);
    }
    updateDirty();
  }

  async function onPickPrinter(id) {
    pr.guard.disarm();
    // Unsaved changes: first save, discard or cancel (answer 4a, 03.12.2026).
    if (id !== pr.current && isDirty()) {
      const choice = await askUnsaved(tk("settings.unsaved_switch"));
      if (choice === null || (choice === "save" && !(await savePrinter(false)))) {
        renderPrinterList(seizu.state);
        return;
      }
    }
    try {
      // The active profile does not need a rebuild, only the form is reset.
      if (id !== seizu.state.active_printer) await seizu.call("select_printer", id);
      const state = await seizu.refresh();
      fillPrinter(printerById(state, id));
    } catch (err) {
      renderPrinterList(seizu.state);
      formError(pr.error, err.key || "error.internal");
    }
  }

  async function onDeletePrinter() {
    if (!pr.current || !pr.guard.confirm()) return;
    try {
      await seizu.call("delete_printer", pr.current);
      const state = await seizu.refresh();
      fillPrinter(printerById(state, state.active_printer));
    } catch (err) {
      formError(pr.error, err.key || "error.internal");
    }
  }

  // Material profiles

  // Order: title, selection list, buttons Save/Save As/Delete, form.
  function buildMaterials(root) {
    mat.select = el("select", { id: "material-select", class: "material-select", "data-i18n-title": "material.title" });
    mat.select.addEventListener("change", () => {
      if (mat.select.value !== "") onPickMaterial(mat.select.value);
    });
    const formNode = el("form", { id: "material-form", novalidate: "" });
    for (const spec of MATERIAL_FIELDS) {
      let input;
      if (spec.text) input = el("input", { type: "text", name: spec.name, autocomplete: "off" });
      else if (spec.choices) {
        input = el("select", { name: spec.name },
          ...spec.choices.map((c) => el("option", { value: c.value, "data-i18n": c.label })));
      } else input = numberInput(spec);
      mat.inputs[spec.name] = input;
      formNode.append(row(spec.label, input, spec.unit, spec.hint));
    }
    mat.error = el("div", { class: "form-error", role: "alert", hidden: "" });
    mat.save = el("button", { type: "button", "data-i18n": "material.save" });
    mat.remove = el("button", { type: "button", class: "danger", "data-i18n": "material.delete" });
    mat.saveAs = el("button", { type: "button", "data-i18n": "material.save_as" });
    mat.guard = deleteGuard(mat.remove, tk("material.delete"), tk("material.delete_confirm"));
    mat.save.addEventListener("click", () => saveMaterial(false));
    mat.remove.addEventListener("click", onDeleteMaterial);
    mat.saveAs.addEventListener("click", () => { mat.guard.disarm(); saveMaterial(true); });
    // Enter in the form saves as well.
    formNode.addEventListener("submit", (event) => { event.preventDefault(); saveMaterial(false); });
    root.append(
      el("h2", { "data-i18n": "material.title" }),
      mat.select,
      el("div", { class: "buttons material-buttons" }, mat.save, mat.saveAs, mat.remove),
      mat.error,
      formNode,
    );
  }

  function renderMaterialList(s) {
    renderList(mat.select, s.materials.map((m) => ({ value: m.name, label: m.name })), s.material);
  }

  function fillMaterial(profile) {
    mat.current = profile ? profile.name : null;
    for (const spec of MATERIAL_FIELDS) {
      mat.inputs[spec.name].value = String(profile ? profile[spec.name] : spec.value);
    }
    formError(mat.error, null);
    if (seizu.state) renderMaterialList(seizu.state);
  }

  async function onPickMaterial(name) {
    mat.guard.disarm();
    try {
      await seizu.call("select_material", name);
      const state = await seizu.refresh();
      fillMaterial(state.materials.find((m) => m.name === name) || null);
    } catch (err) {
      formError(mat.error, err.key || "error.internal");
    }
  }

  function readMaterial() {
    const profile = {};
    for (const spec of MATERIAL_FIELDS) {
      const input = mat.inputs[spec.name];
      if (spec.text) {
        profile[spec.name] = input.value.trim();
        if (profile[spec.name] === "") return null;
        continue;
      }
      if (spec.choices) {
        if (!spec.choices.some((c) => c.value === input.value)) return null;
        profile[spec.name] = input.value;
        continue;
      }
      if (input.value.trim() === "") return null;
      const value = Number(input.value);
      if (!Number.isFinite(value)) return null;
      if (spec.integer && !Number.isInteger(value)) return null;
      if (spec.positive && value <= 0) return null;
      if (spec.min !== undefined && value < spec.min) return null;
      profile[spec.name] = value;
    }
    return profile;
  }

  // "Save" changes the active material profile, its name included. "Save As" creates a new one
  // that becomes active, the name comes from the dialog.
  async function saveMaterial(asNew) {
    const s = seizu.state;
    const taken = (name, except) => s.materials.some((m) => m.name === name && m.name !== except);
    if (asNew) {
      // The name field does not count, only the values must be valid.
      const typed = mat.inputs.name.value;
      if (typed.trim() === "") mat.inputs.name.value = mat.current || "-";
      const profile = readMaterial();
      mat.inputs.name.value = typed;
      if (!profile) {
        formError(mat.error, "material.invalid");
        return;
      }
      let saved = null;
      const name = await askNewName(mat.current || profile.name, async (candidate) => {
        if (taken(candidate, null)) throw { key: "material.name_exists" };
        saved = await seizu.call("save_material", { ...profile, name: candidate }, true);
      });
      if (name === null || !saved) return;
      await finishMaterial(saved);
      return;
    }
    const profile = readMaterial();
    if (!profile) {
      formError(mat.error, "material.invalid");
      return;
    }
    if (taken(profile.name, mat.current)) {
      formError(mat.error, "material.name_exists");
      return;
    }
    try {
      await finishMaterial(await seizu.call("save_material", profile, false));
    } catch (err) {
      formError(mat.error, err.key || "error.internal");
    }
  }

  // After saving: the saved profile is active and shown in the form.
  async function finishMaterial(saved) {
    await seizu.refresh();
    fillMaterial(saved);
    seizu.showInfo(tk("material.saved"));
  }

  async function onDeleteMaterial() {
    if (!mat.current || !mat.guard.confirm()) return;
    try {
      await seizu.call("delete_material", mat.current);
      const state = await seizu.refresh();
      fillMaterial(state.materials.find((m) => m.name === state.material) || null);
    } catch (err) {
      formError(mat.error, err.key || "error.internal");
    }
  }

  function onState(s) {
    if (!pr.filled) {
      general.version.textContent = s.version || "";
      // Language selection: options from get_state; if the saved language is gone in the meantime, the displayed one applies.
      seizu.fillLanguageSelect(general.language);
      general.language.value = s.settings.language;
      if (general.language.value !== s.settings.language) general.language.value = i18n.lang;
      fillPrinter(printerById(s, s.active_printer));
      fillMaterial(s.materials.find((m) => m.name === s.material) || null);
      pr.filled = true;
    } else if (pr.current !== null && pr.current !== s.active_printer) {
      // The active profile has changed outside the form.
      fillPrinter(printerById(s, s.active_printer));
    }
    renderPrinterList(s);
    renderMaterialList(s);
    updateDirty();
    const locked = !!s.job_active;
    for (const input of Object.values(pr.inputs)) input.disabled = locked;
    for (const input of Object.values(mat.inputs)) input.disabled = locked;
    for (const node of [pr.save, pr.remove, pr.saveAs, pr.select, pr.hardDefault, pr.discard, mat.save, mat.remove, mat.saveAs, mat.select]) {
      node.disabled = locked;
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const settingsRoot = document.getElementById("settings-root");
    const printersRoot = document.getElementById("printers-root");
    const materialsRoot = document.getElementById("materials-root");
    buildGeneral(settingsRoot);
    buildPrinters(printersRoot);
    buildMaterials(materialsRoot);
    // The texts are set by app.js as soon as the language file is loaded (language event).
    seizu.onState(onState);
    seizu.on("close.unsaved", onCloseUnsaved);
    if (seizu.state) onState(seizu.state);
    seizu.onLanguage(() => {
      for (const root of [settingsRoot, printersRoot, materialsRoot]) i18n.apply(root);
      updateMaintenanceLimit();
      updateHardHint();
      refreshFormErrors();
      if (seizu.state) general.language.value = i18n.lang;
      if (seizu.state) renderPrinterList(seizu.state);
      if (seizu.state) renderMaterialList(seizu.state);
    });
  });
})();
