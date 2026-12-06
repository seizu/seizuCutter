// Area phone remote control in the tab Calibration: switch on and off, QR code and address,
// selection for several addresses, connection state and disconnect. While switched on, the
// state is reloaded every 2 s and on remote.changed. A folding help shows the firewall commands
// for the operating system of the PC; the app never runs them itself.
(function () {
  "use strict";

  const POLL_MS = 2000;
  // Help text per operating system (status.help.platform)
  const HELP_TEXT = {
    windows: tk("remote.help_windows"),
    macos: tk("remote.help_macos"),
    linux: tk("remote.help_linux"),
  };
  const ui = {};
  let status = null;     // last remote_status
  let address = null;    // address chosen by the user or null
  let timer = null;
  let loading = false;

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

  function btn(id, key, cls) {
    const attrs = { type: "button", id, "data-i18n": key };
    if (cls) attrs.class = cls;
    return el("button", attrs);
  }

  // Local time (hours:minutes) from an ISO time.
  function shortTime(iso) {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "";
    return d.toLocaleTimeString(i18n.lang, { hour: "2-digit", minute: "2-digit" });
  }

  // The QR code arrives ready as SVG from the server (segno, trustworthy). It is parsed and
  // attached as a node, only if it has changed.
  function setQr(svg) {
    if (ui.qr.dataset.svg === svg) return;
    ui.qr.dataset.svg = svg;
    if (!svg) { ui.qr.replaceChildren(); return; }
    const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
    ui.qr.replaceChildren(document.importNode(doc.documentElement, true));
  }

  // Command as a block that is selected completely with one click (user-select: all).
  function commandRow(command) {
    return el("pre", { class: "remote-cmd", text: command });
  }

  // Help text and commands. The commands are rebuilt only when they change or the language
  // changes, so a selection in them stays.
  function renderHelp() {
    const help = status && status.help;
    ui.help.hidden = !help;
    if (!help) return;
    ui.helpText.textContent = t(HELP_TEXT[help.platform] || HELP_TEXT.linux, { port: help.port });
    const joined = (help.commands || []).join("|");
    if (ui.helpCmds.dataset.cmds !== joined || ui.helpCmds.dataset.lang !== i18n.lang) {
      ui.helpCmds.dataset.cmds = joined;
      ui.helpCmds.dataset.lang = i18n.lang;
      ui.helpCmds.replaceChildren(...(help.commands || []).map(commandRow));
    }
  }

  function render() {
    renderHelp();
    const on = !!(status && status.on);
    // Switching on only with a connection to the printer. A running remote control stays on when the connection is lost.
    const printerConnected = !!(seizu.state && seizu.state.connected);
    ui.on.hidden = on;
    ui.on.disabled = !printerConnected;
    ui.needPrinter.hidden = on || printerConnected;
    ui.running.hidden = !on;
    if (!on) {
      setQr("");
      ui.url.textContent = "";
      return;
    }
    setQr(status.qr);
    ui.url.textContent = status.url;
    const addrs = status.addresses || [];
    ui.addressRow.hidden = addrs.length < 2;
    if (addrs.length >= 2) {
      // Rebuild the options only if the list changes, otherwise an open selection box closes.
      const joined = addrs.join("|");
      if (ui.select.dataset.addrs !== joined) {
        ui.select.dataset.addrs = joined;
        ui.select.replaceChildren(...addrs.map((a) => el("option", { value: a, text: a })));
      }
      ui.select.value = status.address;
    }
    ui.loopback.hidden = !(addrs.length === 1 && addrs[0] === "127.0.0.1");
    const since = status.connected_since;
    ui.state.textContent = since ? t("remote.connected", { time: shortTime(since) }) : t("remote.none");
    ui.disconnect.hidden = !since;
  }

  function stopPoll() {
    if (timer !== null) { clearInterval(timer); timer = null; }
  }

  function syncPoll() {
    if (status && status.on) {
      if (timer === null) timer = setInterval(load, POLL_MS);
    } else {
      stopPoll();
    }
  }

  async function load() {
    if (loading) return;
    loading = true;
    try {
      status = await seizu.call("remote_status", address);
      render();
      syncPoll();
    } catch (err) {
      // Polling continues while switched on; only show the message.
      seizu.showError(err);
    } finally {
      loading = false;
    }
  }

  async function act(method) {
    try {
      const result = await seizu.call(method);
      // remote_disconnect returns null: do not overwrite the status, otherwise the panel flashes "off".
      if (method !== "remote_disconnect") status = result;
      if (method === "remote_stop") address = null;
      render();
      syncPoll();
      // After start or disconnect fetch the complete state (address, QR, connection).
      if (method !== "remote_stop") await load();
    } catch (err) {
      seizu.showError(err);
      await load();
    }
  }

  function build(root) {
    ui.on = btn("remote-on", tk("remote.on"), "primary");
    ui.on.addEventListener("click", () => act("remote_start"));
    ui.needPrinter = el("p", { class: "file-hint", id: "remote-needs-printer", "data-i18n": tk("remote.needs_printer") });
    ui.qr = el("div", { class: "remote-qr", id: "remote-qr" });
    ui.url = el("p", { class: "remote-url", id: "remote-url" });
    ui.select = el("select", { id: "remote-address" });
    ui.select.addEventListener("change", () => { address = ui.select.value; load(); });
    ui.addressRow = el("label", { class: "field" },
      el("span", { class: "label", "data-i18n": tk("remote.address") }), ui.select);
    ui.loopback = el("p", { class: "file-warning", id: "remote-loopback", "data-i18n": tk("remote.loopback_only") });
    ui.state = el("p", { class: "remote-state", id: "remote-state" });
    ui.disconnect = btn("remote-disconnect", tk("remote.disconnect"));
    ui.disconnect.addEventListener("click", () => act("remote_disconnect"));
    ui.off = btn("remote-off", tk("remote.off"), "danger");
    ui.off.addEventListener("click", () => act("remote_stop"));
    ui.helpText = el("p", { id: "remote-help-text" });
    ui.helpCmds = el("div", { id: "remote-help-cmds" });
    ui.help = el("details", { class: "remote-help", id: "remote-help" },
      el("summary", { "data-i18n": tk("remote.help_title") }),
      el("p", { "data-i18n": tk("remote.help_same_net") }),
      ui.helpText, ui.helpCmds,
      el("p", { class: "file-hint", "data-i18n": tk("remote.help_note") }));
    ui.help.hidden = true;
    ui.running = el("div", { id: "remote-running" },
      el("p", { class: "file-hint", "data-i18n": tk("remote.scan") }),
      ui.qr, ui.url, ui.addressRow, ui.loopback, ui.state,
      el("div", { class: "buttons" }, ui.disconnect, ui.off), ui.help);
    ui.running.hidden = true;
    root.replaceChildren(el("fieldset", {},
      el("legend", { "data-i18n": tk("remote.title") }),
      el("div", { class: "buttons" }, ui.on), ui.needPrinter, ui.running));
  }

  document.addEventListener("DOMContentLoaded", () => {
    const root = document.getElementById("remote-root");
    if (!root) return;
    build(root);
    seizu.on("remote.changed", load);
    seizu.onState(render);
    seizu.onLanguage(() => { i18n.apply(root); render(); });
    // Fetch the state at start (for example after reloading the UI).
    load();
  });
})();
