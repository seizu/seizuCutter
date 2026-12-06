// Tab File: open file, placement, STL height, material, runtime. Controls the bed preview (preview.js).
// Provided for the tab Cutting (task 24):
//   seizu.preview = {result, cutBlocked, error, pending}
// result: last result of preview() or null
// cutBlocked: true without a motif, with violations, on an error of preview() and while recalculating
// error: error key or null
// On every change the DOM event "seizu:preview" arrives with the same object as detail.
// seizu.refreshPreview() recalculates the preview.
(function () {
  "use strict";

  const STL_INTERVAL_MS = 100;   // at most one set_stl_height at this interval

  const fp = {
    motif: null,        // last motif from Python, with contours
    warnings: [],       // key
    pv: { result: null, error: "job.no_motif", pending: false },
    sig: null,          // material, offset and areas, recalculated on a change
    adopted: false,
    stlValue: null,
    lastStl: 0,
    locked: false,
    langReady: false,   // set texts only once the language file is loaded
  };
  const ui = { num: {} };

  let chain = Promise.resolve();   // all changes to the motif run one after the other
  let stlQueued = false;
  let pvRunning = false;
  let pvAgain = false;
  let generation = 0;     // counts invalidations of the preview
  let openChanges = 0;    // changes that have not arrived in Python yet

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

  function row(labelKey, input, unit) {
    const label = el("label", { class: "field" });
    label.append(el("span", { class: "label", "data-i18n": labelKey }), input);
    label.append(el("span", { class: "unit", text: unit || "" }));
    return label;
  }

  function numberInput(name, step) {
    return el("input", { type: "number", step: step || "any", name });
  }

  function round(value, digits) {
    const f = Math.pow(10, digits);
    return String(Math.round(value * f) / f);
  }

  function formatDuration(seconds) {
    const total = Math.max(0, Math.round(seconds));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const two = (n) => (n < 10 ? "0" : "") + n;
    return h > 0 ? h + ":" + two(m) + ":" + two(s) : m + ":" + two(s);
  }

  function hasMotif() {
    return !!(fp.motif && fp.motif.bounds);
  }

  // Provide the result of the preview

  function publish() {
    const pv = fp.pv;
    const violations = pv.result ? (pv.result.violations || []).length : 0;
    const blocked = !hasMotif() || pv.pending || !pv.result || pv.error !== null || violations > 0;
    seizu.preview = { result: pv.result, cutBlocked: blocked, error: pv.error, pending: pv.pending };
    renderStatus();
    document.dispatchEvent(new CustomEvent("seizu:preview", { detail: seizu.preview }));
  }

  // The motif has changed or is about to change: discard the old result, block cutting.
  function invalidate() {
    fp.pv = { result: null, error: null, pending: true };
    generation += 1;
    if (window.seizuPreview) seizuPreview.setResult(null);
    publish();
  }

  // Calculate the preview. If one is already running, it is calculated once more afterwards, the newest result wins.
  // It is published only if no new invalidation came since the start and no change is pending any more,
  // otherwise pending stays set. The last change of the chain triggers the final calculation.
  async function requestPreview() {
    if (pvRunning) {
      pvAgain = true;
      return;
    }
    pvRunning = true;
    try {
      do {
        pvAgain = false;
        const start = generation;
        let result = null;
        let error = null;
        if (!hasMotif()) {
          error = "job.no_motif";
        } else {
          try {
            result = await seizu.call("preview");
          } catch (err) {
            error = err.key || "error.internal";
            if (!err.key) console.error(err);
          }
        }
        if (pvAgain || generation !== start) {
          pvAgain = true;
          continue;
        }
        if (openChanges > 0) break;
        fp.pv = { result, error, pending: false };
        seizuPreview.setResult(result);
        publish();
      } while (pvAgain);
    } finally {
      pvRunning = false;
    }
  }

  // Execute changes to the motif one after the other. fn sets the result itself.
  function mutate(fn) {
    invalidate();
    openChanges += 1;
    const run = chain.then(fn).finally(() => {
      openChanges -= 1;
      if (openChanges === 0 && fp.pv.pending) requestPreview();
    });
    chain = run.catch(() => {});
    return run;
  }

  function applyMotif(motif, force) {
    fp.motif = motif;
    seizuPreview.setMotif(motif);
    renderFields(force);
    renderStatus();
    invalidate();
    requestPreview();
  }

  function emptyMotif() {
    return Object.assign({}, fp.motif, { contours: [], bounds: null, size: null });
  }

  // Change the placement

  function placementChange(patch) {
    return mutate(async () => {
      try {
        applyMotif(await seizu.call("set_placement", patch));
      } catch (err) {
        seizu.showError(err);
        renderFields(true);
        invalidate();
        requestPreview();
      }
    });
  }

  function readNumber(input) {
    const raw = input.value.trim();
    const n = raw === "" ? NaN : Number(raw);
    if (!Number.isFinite(n)) {
      seizu.showError(tk("file.invalid_number"));
      renderFields(true);
      return null;
    }
    return n;
  }

  function onPlacementField(name) {
    const n = readNumber(ui.num[name]);
    if (n === null) return;
    if (name === "scale" && n <= 0) {
      seizu.showError(tk("file.invalid_number"));
      renderFields(true);
      return;
    }
    placementChange({ [name]: n });
  }

  // Size in mm: uniform scaling, new = old * desired value / current size.
  function onSizeField(axis) {
    const n = readNumber(axis === 0 ? ui.num.width : ui.num.height);
    if (n === null) return;
    const current = fp.motif && fp.motif.size ? fp.motif.size[axis] : 0;
    if (n <= 0 || current <= 0) {
      seizu.showError(tk("file.invalid_number"));
      renderFields(true);
      return;
    }
    placementChange({ scale: fp.motif.placement.scale * n / current });
  }

  function onMovedByMouse(dx, dy) {
    mutate(async () => {
      const p = fp.motif.placement;
      try {
        applyMotif(await seizu.call("set_placement", { x: p.x + dx, y: p.y + dy }));
      } catch (err) {
        seizuPreview.cancelDrag();
        seizu.showError(err);
        invalidate();
        requestPreview();
      }
    });
  }

  // STL height

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  // Remembers the newest slider value. The call reads the value only when it is its turn and the interval
  // of 100 ms is kept, so the last value always reaches Python.
  function scheduleStl() {
    if (stlQueued) return;
    stlQueued = true;
    mutate(async () => {
      const wait = fp.lastStl + STL_INTERVAL_MS - Date.now();
      if (wait > 0) await sleep(wait);
      stlQueued = false;
      const z = fp.stlValue;
      fp.lastStl = Date.now();
      try {
        const motif = await seizu.call("set_stl_height", z);
        fp.warnings = fp.warnings.filter((k) => k !== "stl.empty_section");
        applyMotif(motif, false);
      } catch (err) {
        if (err.key === "stl.empty_section") {
          if (!fp.warnings.includes("stl.empty_section")) fp.warnings.push("stl.empty_section");
          applyMotif(emptyMotif(), false);
        } else {
          seizu.showError(err);
          renderFields(true);
          invalidate();
          requestPreview();
        }
      }
    });
  }

  function onStlInput() {
    fp.stlValue = Number(ui.slider.value);
    ui.stlField.value = round(fp.stlValue, 2);
    scheduleStl();
  }

  // Number field next to the slider: applied only with Enter, when leaving the field or via the
  // arrows (step 0.1 mm), so that no intermediate values are cut while typing. Precision 0.01 mm.
  // Values outside the model are set to the nearest limit, with a hint.
  function onStlField() {
    const stl = fp.motif && fp.motif.stl;
    if (!stl) return;
    const raw = ui.stlField.value.trim().replace(",", ".");
    const n = raw === "" ? NaN : Number(raw);
    if (!Number.isFinite(n)) {
      seizu.showError(tk("file.invalid_number"));
      ui.stlField.value = round(fp.stlValue, 2);
      return;
    }
    // Round first, then clamp: otherwise a rounded value may lie just outside the model.
    const rounded = Math.round(n * 100) / 100;
    const z = Math.min(stl.z_max, Math.max(stl.z_min, rounded));
    if (z !== rounded) seizu.showInfo(tk("file.stl_clamped"), { z: round(z, 2) });
    ui.stlField.value = round(z, 2);
    if (z === fp.stlValue) return;
    fp.stlValue = z;
    ui.slider.value = String(z);
    scheduleStl();
  }

  function onStlKey(e) {
    if (e.key === "Enter") {
      e.preventDefault();
      onStlField();
    } else if (e.key === "Escape") {
      ui.stlField.value = round(fp.stlValue, 2);
    }
  }

  // Open file

  async function onOpen() {
    ui.open.disabled = true;
    try {
      await chain;
      const motif = await seizu.call("open_file");
      if (!motif) return;   // dialog cancelled
      fp.warnings = motif.warnings || [];
      seizu.clearError();
      applyMotif(motif, true);
    } catch (err) {
      seizu.showError(err);
    } finally {
      ui.open.disabled = false;
    }
  }

  // Material

  function onMaterial() {
    const name = ui.material.value;
    mutate(async () => {
      const before = fp.sig;
      try {
        await seizu.call("select_material", name);
      } catch (err) {
        seizu.showError(err);
      }
      // The state delivers the active material, onState recalculates the preview.
      await seizu.refresh().catch((err) => console.warn(err));
      if (fp.sig === before) requestPreview();
    });
  }

  // Display

  function setValue(input, text, force) {
    if (force || document.activeElement !== input) input.value = text;
  }

  function renderFields(force) {
    if (!fp.langReady) return;
    const m = fp.motif;
    const bounded = hasMotif();
    const p = m ? m.placement : null;
    ui.name.textContent = m ? m.name : t("file.none");
    for (const input of Object.values(ui.num)) input.disabled = !bounded;
    ui.mirror.disabled = !bounded;
    if (p) {
      setValue(ui.num.x, round(p.x, 2), force);
      setValue(ui.num.y, round(p.y, 2), force);
      setValue(ui.num.rotation_deg, round(p.rotation_deg, 2), force);
      setValue(ui.num.scale, round(p.scale, 4), force);
      ui.mirror.checked = !!p.mirror;
    }
    if (bounded) {
      setValue(ui.num.width, round(m.size[0], 2), force);
      setValue(ui.num.height, round(m.size[1], 2), force);
    } else {
      ui.num.width.value = "";
      ui.num.height.value = "";
    }
    const stl = m && m.stl;
    ui.stlBox.hidden = !stl;
    if (stl) {
      ui.slider.min = String(stl.z_min);
      ui.slider.max = String(stl.z_max);
      ui.slider.step = "any";
      const busy = stlQueued || document.activeElement === ui.slider;
      if (force || !busy) {
        ui.slider.value = String(stl.z);
        fp.stlValue = stl.z;
        setValue(ui.stlField, round(stl.z, 2), force);
      }
    }
  }

  function line(text, cls) {
    return el("div", { class: cls, text });
  }

  function renderStatus() {
    if (!fp.langReady) return;
    const pv = fp.pv;
    const items = [];
    for (const key of fp.warnings) items.push(line(t(key), "file-warning"));
    const duration = pv.result ? formatDuration(pv.result.est_seconds) : t("file.duration_none");
    ui.duration.textContent = duration;
    if (pv.result && pv.result.z_provisional) items.push(line(t("file.z_provisional"), "file-hint"));
    const violations = pv.result ? (pv.result.violations || []).length : 0;
    if (violations > 0) items.push(line(t("file.violations", { count: violations }), "file-blocked"));
    if (pv.pending) {
      items.push(line(t("file.pending"), "file-hint"));
    } else if (seizu.preview && seizu.preview.cutBlocked) {
      let reason = null;
      if (pv.error) reason = t(pv.error);
      else if (violations > 0) reason = t("job.violations");
      else if (!hasMotif()) reason = t("job.no_motif");
      if (reason) items.push(line(t("file.cut_blocked") + " " + reason, "file-blocked"));
    }
    ui.status.replaceChildren(...items);
  }

  function renderMaterials(s) {
    const names = (s.materials || []).map((m) => m.name);
    const options = names.map((name) => el("option", { value: name, text: name }));
    ui.material.replaceChildren(...options);
    ui.material.value = s.material;
  }

  function stateSignature(s) {
    const material = (s.materials || []).find((m) => m.name === s.material) || null;
    return JSON.stringify([s.material, material, s.calibration, s.active_printer, s.profile, s.areas]);
  }

  async function adopt(s) {
    fp.adopted = true;
    const m = s.motif;
    if (!m) return;
    fp.motif = Object.assign({ contours: [] }, m);
    if (m.bounds) {
      // set_placement without a change fetches the contours.
      try {
        fp.motif = await seizu.call("set_placement", {});
      } catch (err) {
        console.warn("motif not loaded", err);
      }
    }
    seizuPreview.setMotif(fp.motif);
    renderFields(true);
    invalidate();
    requestPreview();
  }

  function onState(s) {
    seizuPreview.setGeometry((s.profile && s.profile.bed) || [256, 256], s.areas);
    renderMaterials(s);
    fp.locked = !!s.job_active;
    ui.fieldset.disabled = fp.locked;
    seizuPreview.setInteractive(!fp.locked);
    const sig = stateSignature(s);
    const changed = fp.sig !== null && fp.sig !== sig;
    fp.sig = sig;
    if (!fp.adopted) {
      adopt(s);
    } else if (changed) {
      invalidate();
      requestPreview();
    }
  }

  // Layout

  function build(root) {
    ui.name = el("span", { class: "file-name" });
    ui.open = el("button", { type: "button", class: "primary", "data-i18n": "file.open" });
    ui.open.addEventListener("click", onOpen);

    for (const name of ["width", "height", "x", "y", "rotation_deg", "scale"]) ui.num[name] = numberInput(name);
    ui.num.width.min = "0";
    ui.num.height.min = "0";
    ui.num.scale.min = "0";
    ui.num.width.addEventListener("change", () => onSizeField(0));
    ui.num.height.addEventListener("change", () => onSizeField(1));
    for (const name of ["x", "y", "rotation_deg", "scale"]) {
      ui.num[name].addEventListener("change", () => onPlacementField(name));
    }
    ui.mirror = el("input", { type: "checkbox", name: "mirror" });
    ui.mirror.addEventListener("change", () => placementChange({ mirror: ui.mirror.checked }));
    const mirrorLabel = el("label", { class: "field" });
    mirrorLabel.append(el("span", { class: "label", "data-i18n": "file.mirror" }), ui.mirror);

    ui.slider = el("input", { type: "range", name: "stl_z" });
    ui.slider.addEventListener("input", onStlInput);
    // Without min and max in the field: the arrows step in a 0.1 mm grid, clamping happens in onStlField.
    ui.stlField = el("input", { type: "number", step: "0.1", name: "stl_z_value", class: "stl-value" });
    ui.stlField.addEventListener("change", onStlField);
    ui.stlField.addEventListener("keydown", onStlKey);
    ui.stlBox = el("div", { class: "field stl-field" },
      el("span", { class: "label", "data-i18n": "file.stl_height" }),
      ui.slider,
      el("span", { class: "unit" }, ui.stlField, " mm"),
    );
    ui.stlBox.hidden = true;

    ui.material = el("select", { name: "material" });
    ui.material.addEventListener("change", onMaterial);
    ui.duration = el("span", { class: "duration" });
    ui.status = el("div", { class: "file-status", role: "status" });

    ui.fieldset = el("fieldset", { class: "plain" },
      el("div", { class: "file-head" }, ui.open, ui.name),
      el("fieldset", {},
        el("legend", { "data-i18n": "file.placement" }),
        row(tk("file.width"), ui.num.width, "mm"),
        row(tk("file.height"), ui.num.height, "mm"),
        row(tk("file.position_x"), ui.num.x, "mm"),
        row(tk("file.position_y"), ui.num.y, "mm"),
        row(tk("file.rotation"), ui.num.rotation_deg, "°"),
        row(tk("file.scale"), ui.num.scale, ""),
        mirrorLabel,
        ui.stlBox,
      ),
      el("fieldset", {},
        row(tk("file.material"), ui.material, ""),
        row(tk("file.duration"), ui.duration, ""),
      ),
      ui.status,
    );
    root.replaceChildren(ui.fieldset);
  }

  document.addEventListener("DOMContentLoaded", () => {
    const root = document.getElementById("tab-file");
    build(root);
    seizuPreview.onMove(onMovedByMouse);
    seizu.refreshPreview = () => { invalidate(); return requestPreview(); };
    seizu.onState(onState);
    if (seizu.state) onState(seizu.state);
    seizu.onLanguage(() => {
      fp.langReady = true;
      i18n.apply(root);
      renderFields(false);
      renderStatus();
    });
    renderFields(true);
    publish();
  });
})();
