// Skeleton: bridge to Python (seizu.call), event dispatcher (seizu.onEvent), state, tabs, header.
// This script is in the head of the page so that window.seizu exists before Python sends the first event.
(function () {
  "use strict";

  const bridgeReady = new Promise((resolve) => {
    if (window.pywebview && window.pywebview.api) resolve();
    else window.addEventListener("pywebviewready", () => resolve(), { once: true });
  });

  const REFRESH_ON = ["printer", "safety", "job", "cal", "close", "remote", "motion"];
  const handlers = new Map();      // event name: list of functions
  const stateListeners = [];       // are called after every get_state
  const languageListeners = [];    // are called after a language change
  const queued = [];               // events before the UI has started
  let started = false;
  let connecting = false;
  let infoTimer = null;

  const seizu = {
    state: null,

    // Calls Api.<method>. Resolves with data, throws an Error with key and data on ok=false.
    async call(method, ...args) {
      await bridgeReady;
      const fn = window.pywebview.api[method];
      if (typeof fn !== "function") throw errorWithKey("error.internal");
      const result = await fn(...args);
      if (!result || !result.ok) {
        const err = errorWithKey((result && result.error) || "error.internal");
        err.data = result ? result.data : null;
        throw err;
      }
      return result.data;
    },

    // Called from Python via evaluate_js. Before the UI has started, events are remembered.
    onEvent(name, payload) {
      if (!started) {
        queued.push([name, payload]);
        return;
      }
      dispatch(name, payload);
    },

    on(name, fn) {
      if (!handlers.has(name)) handlers.set(name, []);
      handlers.get(name).push(fn);
    },
    onState(fn) { stateListeners.push(fn); },
    onLanguage(fn) { languageListeners.push(fn); },

    async refresh() {
      this.state = await this.call("get_state");
      for (const fn of stateListeners) safe(fn, this.state);
      return this.state;
    },

    // params: optional values for placeholders in the text
    showError(err, params) {
      const key = typeof err === "string" ? err : (err && err.key) || "error.internal";
      if (typeof err !== "string" && !(err && err.key)) console.error(err);
      const bar = document.getElementById("error-bar");
      document.getElementById("error-text").textContent = t(key, params);
      bar.dataset.key = key;
      bar.hidden = false;
    },
    clearError() { document.getElementById("error-bar").hidden = true; },

    showInfo(key, params) {
      const bar = document.getElementById("info-bar");
      bar.textContent = t(key, params);
      bar.dataset.key = key;
      bar.hidden = false;
      clearTimeout(infoTimer);
      infoTimer = setTimeout(() => { bar.hidden = true; }, 4000);
    },

    // Switch the language: save, set the texts again, redraw header and forms.
    async setLanguage(lang) {
      await this.call("set_language", lang);
      if (this.state) this.state.settings.language = lang;
      await applyLanguage(lang);
    },

    // Fills a language selection with the languages from get_state (folder i18n), display name from lang.name.
    fillLanguageSelect(select) {
      const languages = (this.state && this.state.languages) || [];
      const options = languages.map((lang) => {
        const option = document.createElement("option");
        option.value = lang.code;
        option.textContent = lang.name;
        return option;
      });
      select.replaceChildren(...options);
      select.value = i18n.lang;
    },

    selectTab(name) {
      for (const b of document.querySelectorAll("#tabs [data-tab]")) {
        const on = b.dataset.tab === name;
        b.classList.toggle("active", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      }
      for (const p of document.querySelectorAll(".tabpanel")) p.classList.toggle("active", p.dataset.panel === name);
    },
  };
  window.seizu = seizu;

  function errorWithKey(key) {
    const err = new Error(key);
    err.key = key;
    return err;
  }

  function safe(fn, ...args) {
    try { fn(...args); } catch (err) { console.error(err); }
  }

  function dispatch(name, payload) {
    if (name === "cal.error") seizu.showError((payload && payload.error) || "error.internal");
    if (name === "job.finished") seizu.showInfo(tk("job.finished"));
    if (name === "job.aborted") seizu.showInfo(tk("job.aborted"));
    if (name === "motion.reference_adopted") seizu.showInfo(tk("motion.reference_adopted"));
    if (name === "close.confirm" && seizu.state) seizu.state.stop_enabled = !!(payload && payload.stop_enabled);
    for (const fn of handlers.get(name) || []) safe(fn, payload);
    for (const fn of handlers.get("*") || []) safe(fn, name, payload);
    if (REFRESH_ON.some((p) => name.startsWith(p + "."))) {
      seizu.refresh().catch((err) => console.warn("state not loaded", err));
    }
  }

  async function applyLanguage(lang) {
    await i18n.use(lang);
    const select = document.getElementById("lang-select");
    if (select) select.value = i18n.lang;
    renderHeader();
    renderDamaged();
    for (const fn of languageListeners) safe(fn, i18n.lang);
  }

  // Header: connection status, connect, emergency stop

  function renderHeader() {
    const s = seizu.state;
    const text = document.getElementById("conn-text");
    const dot = document.getElementById("conn-dot");
    const connect = document.getElementById("btn-connect");
    const stop = document.getElementById("btn-stop");
    const hardwarePending = document.getElementById("hw-pending");
    if (!s) {
      text.textContent = t("conn.disconnected");
      return;
    }
    let key = s.connected ? tk("conn.connected") : tk("conn.disconnected");
    let level = s.connected ? "ok" : "off";
    if (s.connection_lost) { key = tk("conn.lost"); level = "bad"; }
    const status = t(key) + (s.simulate ? " (" + t("conn.simulated") + ")" : "");
    const active = (s.printers || []).find((p) => p.id === s.active_printer);
    text.textContent = active ? t("conn.with_printer", { name: active.name, status }) : status;
    dot.className = "dot " + level;
    // One button: "Connect", and while connected "Disconnect" (05.12.2026)
    const linked = s.connected && !s.connection_lost;
    connect.dataset.mode = linked ? "disconnect" : "connect";
    connect.disabled = connecting || (linked && !!s.disconnect_busy);
    connect.textContent = connecting ? t("conn.connecting") : t(linked ? "conn.disconnect" : "conn.connect");
    connect.title = linked && s.disconnect_busy ? t("printer.disconnect_busy") : "";
    hardwarePending.hidden = !(s.profile && s.profile.hardware_test_pending && !s.simulate);
    // The emergency stop is always visible, but only usable with stop_enabled.
    stop.disabled = !s.stop_enabled;
    stop.title = s.job_active && !s.stop_enabled ? t("safety.stop_unavailable") : t("stop.hint");
  }

  function renderDamaged() {
    const bar = document.getElementById("damaged-bar");
    const files = seizu.state ? seizu.state.config_damaged : [];
    bar.hidden = !files || files.length === 0;
    if (!bar.hidden) bar.textContent = t("config.damaged") + " " + files.join(", ");
  }

  // Names of the connection fields in the printer form (printer.incomplete)
  const CONNECTION_FIELDS = {
    host: tk("settings.host"),
    serial: tk("settings.serial"),
    access_code: tk("settings.access_code"),
  };

  async function onConnect() {
    connecting = true;
    renderHeader();
    let missing = null;
    try {
      await seizu.call("connect");
    } catch (err) {
      if (err.key === "printer.incomplete" && err.data && Array.isArray(err.data.missing)) {
        missing = err.data.missing.filter((name) => name in CONNECTION_FIELDS);
        seizu.showError(err, { fields: missing.map((name) => t(CONNECTION_FIELDS[name])).join(", ") });
      } else {
        seizu.showError(err);
      }
    } finally {
      connecting = false;
      await seizu.refresh().catch((err) => console.warn(err));
    }
    // Missing connection data: open the settings at the first empty field
    if (missing && missing.length > 0) {
      seizu.selectTab("settings");
      const input = document.querySelector(`#tab-settings [name=${missing[0]}]`);
      if (input) input.focus();
    }
  }

  async function onDisconnect() {
    try {
      await seizu.call("disconnect");
      // An earlier refusal is obsolete now
      if (document.getElementById("error-bar").dataset.key === "printer.disconnect_busy") seizu.clearError();
    } catch (err) {
      seizu.showError(err);
    }
    await seizu.refresh().catch((err) => console.warn(err));
  }

  function onConnectButton(event) {
    if (event.currentTarget.dataset.mode === "disconnect") onDisconnect();
    else onConnect();
  }

  async function onStop() {
    try {
      await seizu.call("stop");
    } catch (err) {
      seizu.showError(err);
    }
    await seizu.refresh().catch((err) => console.warn(err));
  }

  async function onLanguageSelect(event) {
    try {
      await seizu.setLanguage(event.target.value);
    } catch (err) {
      event.target.value = i18n.lang;
      seizu.showError(err);
    }
  }

  async function start() {
    const select = document.getElementById("lang-select");
    select.addEventListener("change", onLanguageSelect);
    document.getElementById("btn-connect").addEventListener("click", onConnectButton);
    document.getElementById("btn-stop").addEventListener("click", onStop);
    document.getElementById("error-close").addEventListener("click", () => seizu.clearError());
    for (const b of document.querySelectorAll("#tabs [data-tab]")) {
      b.addEventListener("click", () => seizu.selectTab(b.dataset.tab));
    }
    seizu.selectTab("file");
    seizu.onState(() => { renderHeader(); renderDamaged(); });

    try {
      await i18n.use(i18n.DEFAULT_LANG);   // Texts at once, before the state is there
      await seizu.refresh();
      seizu.fillLanguageSelect(select);
      await applyLanguage(seizu.state.settings.language);
    } catch (err) {
      seizu.showError(err);
    }
    started = true;
    for (const [name, payload] of queued.splice(0)) dispatch(name, payload);
  }

  document.addEventListener("DOMContentLoaded", start);
})();
