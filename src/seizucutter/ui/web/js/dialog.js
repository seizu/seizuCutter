// Small modal dialog: seizu.dialog(options) returns the value of the chosen button.
// Escape, a click outside the dialog and a button with value null yield null.
// options:
// textKey, params, hintKey   text and optional hint
// notes: [{key, params, cls}]  further paragraphs, cls "warn" or "error"
// checks: [{key, params}]      confirmations; buttons with needsChecks only when all are ticked
// input: {value}               text field, for example for a name. onChoose(value, text) gets its content,
// Enter in the field selects the primary button. The field gets the focus first.
//   buttons: [{key, value, primary, danger, disabled, titleKey, disabledHintKey, needsChecks}]
// disabledHintKey: hint shown above the buttons as long as the button is locked via disabled
// onChoose(value, text): async; if it throws an error, the dialog stays open and shows it (not for null)
// onOpen(control): control.setButton(value, {disabled, titleKey}) changes a button while the dialog is open
// focusValue: value of the button that gets the focus first (otherwise the first usable element)
(function () {
  "use strict";

  let open = null;   // The dialog that is currently open closes with null before a new one appears.

  function paragraph(cls, key, params) {
    const node = document.createElement("p");
    node.className = cls;
    node.textContent = t(key, params);
    return node;
  }

  function dialog(options) {
    if (open) open(null);
    return new Promise((resolve) => {
      const previousFocus = document.activeElement;
      const overlay = document.createElement("div");
      overlay.className = "dialog-overlay";
      const box = document.createElement("div");
      box.className = "dialog";
      box.setAttribute("role", "dialog");
      box.setAttribute("aria-modal", "true");

      box.append(paragraph("dialog-text", options.textKey, options.params));
      if (options.hintKey) box.append(paragraph("dialog-hint", options.hintKey, options.params));
      for (const note of options.notes || []) {
        box.append(paragraph("dialog-note " + (note.cls || ""), note.key, note.params));
      }

      const checks = [];
      for (const spec of options.checks || []) {
        const label = document.createElement("label");
        label.className = "dialog-check";
        const input = document.createElement("input");
        input.type = "checkbox";
        if (spec.name) input.name = spec.name;
        const span = document.createElement("span");
        span.textContent = t(spec.key, spec.params);
        label.append(input, span);
        input.addEventListener("change", updateButtons);
        checks.push(input);
        box.append(label);
      }

      let textInput = null;
      if (options.input) {
        textInput = document.createElement("input");
        textInput.type = "text";
        textInput.className = "dialog-input";
        textInput.autocomplete = "off";
        textInput.value = options.input.value || "";
        textInput.addEventListener("keydown", (event) => {
          if (event.key !== "Enter") return;
          event.preventDefault();
          const primary = buttons.find((b) => b.spec.primary && !b.button.disabled);
          if (primary) choose(primary.spec.value === undefined ? null : primary.spec.value);
        });
        box.append(textInput);
      }

      const error = document.createElement("p");
      error.className = "dialog-error";
      error.setAttribute("role", "alert");
      error.hidden = true;
      box.append(error);

      const row = document.createElement("div");
      row.className = "buttons dialog-buttons";
      const buttons = [];   // {spec, button}
      let busy = false;
      for (const spec of options.buttons || []) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = t(spec.key);
        if (spec.value !== undefined && spec.value !== null) button.dataset.value = String(spec.value);
        if (spec.primary) button.classList.add("primary");
        if (spec.danger) button.classList.add("danger");
        const entry = { spec: Object.assign({}, spec), button, hint: null };
        if (spec.disabledHintKey) {
          entry.hint = paragraph("dialog-note error", spec.disabledHintKey);
          box.append(entry.hint);
        }
        button.addEventListener("click", () => choose(entry.spec.value === undefined ? null : entry.spec.value));
        buttons.push(entry);
        row.append(button);
      }
      box.append(row);
      overlay.append(box);

      function allChecked() {
        return checks.every((input) => input.checked);
      }

      function updateButtons() {
        for (const { spec, button } of buttons) {
          button.disabled = busy || !!spec.disabled || (!!spec.needsChecks && !allChecked());
          button.title = spec.titleKey ? t(spec.titleKey) : "";
        }
        for (const { spec, hint } of buttons) if (hint) hint.hidden = !spec.disabled;
        for (const input of checks) input.disabled = busy;
        if (textInput) textInput.disabled = busy;
      }

      function focusable() {
        return [...(textInput ? [textInput] : []), ...checks, ...buttons.map((b) => b.button)].filter((node) => !node.disabled);
      }

      async function choose(value) {
        if (busy) return;
        if (value === null || !options.onChoose) {
          close(value);
          return;
        }
        busy = true;
        error.hidden = true;
        updateButtons();
        try {
          await options.onChoose(value, textInput ? textInput.value : undefined);
        } catch (err) {
          if (!(err && err.key)) console.error(err);
          busy = false;
          // Closed in the meantime (for example by a new dialog): the error no longer belongs here.
          if (open !== close) return;
          error.textContent = t((err && err.key) || "error.internal");
          error.hidden = false;
          updateButtons();
          return;
        }
        busy = false;
        if (open === close) close(value);
      }

      function close(value) {
        if (open !== close) return;
        document.removeEventListener("keydown", onKey, true);
        overlay.remove();
        open = null;
        if (previousFocus && typeof previousFocus.focus === "function") previousFocus.focus();
        resolve(value);
      }

      function onKey(event) {
        if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          if (!busy) close(null);
        } else if (event.key === "Tab") {
          // The focus stays in the dialog.
          const items = focusable();
          event.preventDefault();
          if (items.length === 0) return;
          const index = items.indexOf(document.activeElement);
          const next = event.shiftKey ? index - 1 : index + 1;
          items[(next + items.length) % items.length].focus();
        }
      }

      overlay.addEventListener("mousedown", (event) => {
        if (event.target === overlay && !busy) close(null);
      });
      document.addEventListener("keydown", onKey, true);
      open = close;
      updateButtons();
      document.body.append(overlay);
      if (options.onOpen) {
        options.onOpen({
          setButton(value, change) {
            const entry = buttons.find((b) => b.spec.value === value);
            if (!entry) return;
            Object.assign(entry.spec, change);
            updateButtons();
          },
          get open() { return open === close; },
        });
      }
      const preferred = buttons.find((b) => options.focusValue !== undefined && b.spec.value === options.focusValue);
      const first = preferred && !preferred.button.disabled ? preferred.button : focusable()[0];
      if (first) first.focus();
      if (first === textInput) textInput.select();
    });
  }

  window.seizu = window.seizu || {};
  window.seizu.dialog = dialog;
})();
