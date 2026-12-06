// Bed preview as SVG in knife coordinates (mm, origin front left, Y upwards).
// Draws bed frame, areas, motif or tool path. Zoom with the mouse wheel, panning the view
// with the middle mouse button, moving the motif with the left mouse button on the motif.
// The data is set by filepanel.js, this script knows neither Python nor the file panel.
(function () {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const MIN_PPM = 0.3;     // pixels per mm, smallest value
  const MAX_PPM = 120;
  const HIT_MARGIN_PX = 6; // hit area around the motif in pixels

  const state = {
    bed: [256, 256],
    areas: null,
    motif: null,          // {contours: [{points, closed}], bounds}
    result: null,         // result of preview(): alignment, contours, violations
    showNumbers: false,
    interactive: true,
    view: null,           // {cx, cy, ppm}: centre in mm and pixels per mm
    fitted: false,
    drag: null,
    onMove: null,
  };
  const ui = {};

  function svgEl(tag, attrs, parent) {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, String(v));
    if (parent) parent.append(node);
    return node;
  }

  function pointsAttr(points) {
    return points.map((p) => p[0] + "," + p[1]).join(" ");
  }

  // Coordinates

  // Mouse event in knife coordinates (mm). Returns null as long as the preview is not built.
  function clientToKnife(event) {
    if (!ui.svg) return null;
    const ctm = ui.svg.getScreenCTM();
    if (!ctm) return null;
    const pt = ui.svg.createSVGPoint();
    pt.x = event.clientX;
    pt.y = event.clientY;
    const p = pt.matrixTransform(ctm.inverse());
    return { x: p.x, y: -p.y };
  }

  function size() {
    const rect = ui.svg.getBoundingClientRect();
    return { w: rect.width, h: rect.height };
  }

  function applyView() {
    if (!ui.svg || !state.view) return;
    const { w, h } = size();
    if (w <= 0 || h <= 0) return;
    const v = state.view;
    const vw = w / v.ppm;
    const vh = h / v.ppm;
    ui.svg.setAttribute("viewBox", [v.cx - vw / 2, -(v.cy + vh / 2), vw, vh].join(" "));
    // Font size of the numbers: 12 pixels, converted to user units (mm)
    ui.svg.style.setProperty("--num-size", String(12 / v.ppm));
  }

  function fit() {
    if (!ui.svg) return;
    const { w, h } = size();
    if (w <= 0 || h <= 0) return;
    const margin = 12;
    const ppm = Math.min((w - 2 * margin) / state.bed[0], (h - 2 * margin) / state.bed[1]);
    state.view = { cx: state.bed[0] / 2, cy: state.bed[1] / 2, ppm: Math.max(MIN_PPM, ppm) };
    state.fitted = true;
    applyView();
  }

  // Drawing

  function rectFrom(area, cls, parent) {
    const [x0, y0, x1, y1] = area;
    return svgEl("rect", { x: x0, y: y0, width: x1 - x0, height: y1 - y0, class: cls }, parent);
  }

  function drawStatic() {
    if (!ui.stat) return;
    ui.stat.replaceChildren();
    rectFrom([0, 0, state.bed[0], state.bed[1]], "pv-bed", ui.stat);
    const a = state.areas;
    if (a) {
      if (a.allowed) rectFrom(a.allowed, "pv-allowed", ui.stat);
      if (a.soft) rectFrom(a.soft, "pv-soft", ui.stat);
      if (a.hard) rectFrom(a.hard, "pv-hard", ui.stat);
    }
  }

  // Travel moves: from the end of a path to the start of the next one, the alignment cut comes first.
  // surface: the contour swivels on the surface at its corners (corner mode B, 05.12.2026).
  function paths(result) {
    const list = [];
    if (result.alignment && result.alignment.length) list.push({ points: result.alignment, surface: false });
    const surface = result.surface || [];
    (result.contours || []).forEach((c, i) => {
      if (c.length) list.push({ points: c, surface: !!surface[i] });
    });
    return list;
  }

  function drawDynamic() {
    if (!ui.dyn) return;
    ui.dyn.replaceChildren();
    ui.dyn.removeAttribute("transform");
    const result = state.result;
    if (result) {
      const list = paths(result);
      for (let i = 1; i < list.length; i++) {
        const prev = list[i - 1].points;
        const from = prev[prev.length - 1];
        const to = list[i].points[0];
        svgEl("line", { x1: from[0], y1: from[1], x2: to[0], y2: to[1], class: "pv-travel" }, ui.dyn);
      }
      for (const p of list) {
        svgEl("polyline", { points: pointsAttr(p.points), class: p.surface ? "pv-cut pv-surface" : "pv-cut" }, ui.dyn);
      }
      if (state.showNumbers) {
        list.forEach(({ points: p }, i) => {
          const text = svgEl("text", { x: p[0][0], y: -p[0][1], class: "pv-num" }, ui.dyn);
          text.setAttribute("transform", "scale(1,-1)");
          text.textContent = String(i + 1);
        });
      }
      for (const v of result.violations || []) {
        if (v.x === null || v.x === undefined || v.y === null || v.y === undefined) continue;
        const dot = svgEl("circle", { cx: v.x, cy: v.y, r: 2, class: "pv-violation" }, ui.dyn);
        const title = svgEl("title", {}, dot);
        title.textContent = String(v.reason || "");
      }
    } else if (state.motif) {
      for (const c of state.motif.contours || []) {
        svgEl(c.closed ? "polygon" : "polyline", { points: pointsAttr(c.points), class: "pv-motif" }, ui.dyn);
      }
    }
  }

  function render() {
    if (!ui.svg) return;
    drawStatic();
    drawDynamic();
  }

  // Mouse

  function motifHit(event) {
    const m = state.motif;
    if (!m || !m.bounds || !state.interactive) return false;
    const k = clientToKnife(event);
    if (!k) return false;
    const margin = HIT_MARGIN_PX / state.view.ppm;
    const [x0, y0, x1, y1] = m.bounds;
    return k.x >= x0 - margin && k.x <= x1 + margin && k.y >= y0 - margin && k.y <= y1 + margin;
  }

  function onWheel(event) {
    event.preventDefault();
    const k = clientToKnife(event);
    if (!k || !state.view) return;
    const v = state.view;
    const factor = event.deltaY < 0 ? 1.15 : 1 / 1.15;
    const ppm = Math.min(MAX_PPM, Math.max(MIN_PPM, v.ppm * factor));
    if (ppm === v.ppm) return;
    // The point under the pointer stays in the same place.
    v.cx = k.x - (k.x - v.cx) * v.ppm / ppm;
    v.cy = k.y - (k.y - v.cy) * v.ppm / ppm;
    v.ppm = ppm;
    applyView();
  }

  function onDown(event) {
    if (state.drag) return;
    if (event.button === 1) {
      event.preventDefault();
      state.drag = { type: "pan", x: event.clientX, y: event.clientY };
    } else if (event.button === 0 && motifHit(event)) {
      state.drag = { type: "motif", start: clientToKnife(event), dx: 0, dy: 0 };
    } else {
      return;
    }
    state.drag.id = event.pointerId;
    ui.svg.setPointerCapture(event.pointerId);
    ui.svg.classList.add(state.drag.type === "pan" ? "panning" : "dragging");
  }

  function onMovePointer(event) {
    const d = state.drag;
    if (!d || d.id !== event.pointerId) return;
    if (d.type === "pan") {
      state.view.cx -= (event.clientX - d.x) / state.view.ppm;
      state.view.cy += (event.clientY - d.y) / state.view.ppm;
      d.x = event.clientX;
      d.y = event.clientY;
      applyView();
    } else {
      const k = clientToKnife(event);
      if (!k) return;
      d.dx = k.x - d.start.x;
      d.dy = k.y - d.start.y;
      // Only a shift of the display, the placement is set only on release.
      ui.dyn.setAttribute("transform", "translate(" + d.dx + " " + d.dy + ")");
    }
  }

  function endDrag(event, cancelled) {
    const d = state.drag;
    if (!d || d.id !== event.pointerId) return;
    state.drag = null;
    ui.svg.classList.remove("panning", "dragging");
    if (d.type !== "motif") return;
    const moved = !cancelled && Math.hypot(d.dx, d.dy) * state.view.ppm >= 2;
    if (moved && state.onMove) state.onMove(d.dx, d.dy);
    else ui.dyn.removeAttribute("transform");
  }

  function onHover(event) {
    if (state.drag) return;
    ui.svg.classList.toggle("over-motif", motifHit(event));
  }

  // Layout

  function legendItem(cls, key) {
    const item = document.createElement("span");
    item.className = "pv-legend-item";
    const swatch = document.createElement("span");
    swatch.className = "pv-swatch " + cls;
    const label = document.createElement("span");
    label.dataset.i18n = key;
    item.append(swatch, label);
    return item;
  }

  function build(root) {
    const bar = document.createElement("div");
    bar.className = "pv-toolbar";
    const numbers = document.createElement("label");
    ui.numbers = document.createElement("input");
    ui.numbers.type = "checkbox";
    const numbersText = document.createElement("span");
    numbersText.dataset.i18n = "preview.numbers";
    numbers.append(ui.numbers, numbersText);
    const reset = document.createElement("button");
    reset.type = "button";
    reset.dataset.i18n = "preview.reset";
    bar.append(numbers, reset);
    const legend = document.createElement("div");
    legend.className = "pv-legend";
    legend.append(
      legendItem("pv-allowed", "preview.legend_allowed"),
      legendItem("pv-soft", "preview.legend_soft"),
      legendItem("pv-hard", "preview.legend_hard"),
      legendItem("pv-cut", "preview.legend_cut"),
      legendItem("pv-surface", "preview.legend_surface"),
      legendItem("pv-travel", "preview.legend_travel"),
      legendItem("pv-violation", "preview.legend_violation"),
    );

    ui.svg = svgEl("svg", { class: "pv-svg", preserveAspectRatio: "xMidYMid meet" });
    ui.flip = svgEl("g", { transform: "scale(1,-1)" }, ui.svg);
    ui.stat = svgEl("g", {}, ui.flip);
    ui.dyn = svgEl("g", {}, ui.flip);
    root.replaceChildren(bar, ui.svg, legend);

    ui.numbers.addEventListener("change", () => {
      state.showNumbers = ui.numbers.checked;
      drawDynamic();
    });
    reset.addEventListener("click", fit);
    ui.svg.addEventListener("wheel", onWheel, { passive: false });
    ui.svg.addEventListener("pointerdown", onDown);
    ui.svg.addEventListener("pointermove", (e) => { onMovePointer(e); onHover(e); });
    ui.svg.addEventListener("pointerup", (e) => endDrag(e, false));
    ui.svg.addEventListener("pointercancel", (e) => endDrag(e, true));
    // The middle button should not trigger autoscroll.
    ui.svg.addEventListener("auxclick", (e) => e.preventDefault());
    ui.svg.addEventListener("mousedown", (e) => { if (e.button === 1) e.preventDefault(); });

    new ResizeObserver(() => {
      if (!state.fitted) fit();
      else applyView();
    }).observe(ui.svg);
  }

  function setLabel() {
    if (ui.svg) ui.svg.setAttribute("aria-label", t("preview.label"));
  }

  const api = {
    // Bed size and areas from get_state. If the bed changes, the view is fitted again.
    setGeometry(bed, areas) {
      const changed = bed[0] !== state.bed[0] || bed[1] !== state.bed[1];
      state.bed = [bed[0], bed[1]];
      state.areas = areas;
      if (changed) state.fitted = false;
      drawStatic();
      if (changed || !state.fitted) fit();
    },
    // Motif (with contours and bounds) or null. Resets a running shift.
    setMotif(motif) {
      state.motif = motif;
      if (!state.fitted) fit();
      drawDynamic();
    },
    // Result of preview() or null (then the motif contours are shown).
    setResult(result) {
      state.result = result;
      drawDynamic();
    },
    // Called with the shift in mm when the mouse button is released after dragging.
    onMove(fn) { state.onMove = fn; },
    cancelDrag() { if (ui.dyn) ui.dyn.removeAttribute("transform"); },
    setInteractive(on) { state.interactive = !!on; },
    fit,
    clientToKnife,
    relabel: setLabel,
  };
  window.seizuPreview = api;

  document.addEventListener("DOMContentLoaded", () => {
    const root = document.getElementById("bed-preview");
    if (!root) return;
    build(root);
    render();
    seizu.onLanguage(() => { i18n.apply(root); setLabel(); });
  });
})();
