// Camera (spec 14): collapsible area. On expanding camera_open and <img src=url>, on collapsing camera_close.
// The stream only runs while the area is open. Errors (camera.ffmpeg_missing, camera.unavailable,
// camera.simulated) are shown as a hint in the area. If the stream ends without an error (the P1 closes the
// connection), camera.stopped is shown there instead of a frozen image. For this to arrive, the
// state is loaded on the error event of the image and every 5 s while the area is open.
(function () {
  "use strict";

  const POLL_MS = 5000;
  const cam = { url: null, error: null, opening: false, generation: 0, poll: null };
  const ui = {};

  function render() {
    if (!ui.container) return;
    const s = seizu.state;
    // An error that only occurs after opening (for example ffmpeg missing) arrives via the state.
    const camState = s && s.camera && s.camera.open ? s.camera : null;
    const stateError = camState ? camState.error : null;
    const error = cam.error || stateError;
    // Ended silently: area open, server there, source no longer delivers, no error.
    const stopped = !error && !cam.opening && !!cam.url && !!camState && camState.running === false;
    const message = error || (stopped ? "camera.stopped" : null);
    ui.hint.hidden = !message && !cam.opening;
    ui.hint.className = message ? "file-warning camera-hint" : "file-hint camera-hint";
    ui.hint.textContent = message ? t(message) : (cam.opening ? t("camera.opening") : "");
    ui.img.hidden = !cam.url || !!message;
    ui.img.alt = t("camera.title");
  }

  async function openCamera() {
    const generation = ++cam.generation;
    cam.error = null;
    cam.opening = true;
    render();
    try {
      const data = await seizu.call("camera_open");
      if (generation !== cam.generation) return;   // collapsed in the meantime
      cam.url = data.url;
      ui.img.src = data.url;
      startPolling();
      // Fresh state, otherwise a server that ended silently before would still count as ended.
      await seizu.refresh().catch((err) => console.warn(err));
    } catch (err) {
      if (generation !== cam.generation) return;
      cam.error = err.key || "camera.unavailable";
    } finally {
      if (generation === cam.generation) cam.opening = false;
      render();
    }
  }

  function startPolling() {
    stopPolling();
    cam.poll = setInterval(() => {
      if (ui.panel.open && cam.url) seizu.refresh().catch((err) => console.warn(err));
    }, POLL_MS);
  }

  function stopPolling() {
    if (cam.poll !== null) clearInterval(cam.poll);
    cam.poll = null;
  }

  async function closeCamera() {
    stopPolling();
    cam.generation += 1;
    cam.url = null;
    cam.error = null;
    cam.opening = false;
    ui.img.removeAttribute("src");
    render();
    try {
      await seizu.call("camera_close");
    } catch (err) {
      console.warn(err);
    }
  }

  function onToggle() {
    if (ui.panel.open) openCamera();
    else closeCamera();
  }

  document.addEventListener("DOMContentLoaded", () => {
    ui.panel = document.getElementById("camera-panel");
    ui.container = document.getElementById("camera-container");
    if (!ui.panel || !ui.container) return;
    ui.img = document.createElement("img");
    ui.img.id = "camera-image";
    ui.img.className = "camera-image";
    ui.img.alt = "";
    ui.img.hidden = true;
    // If the stream breaks off, the state gives the reason.
    ui.img.addEventListener("error", () => {
      if (cam.url) seizu.refresh().catch((err) => console.warn(err));
    });
    ui.hint = document.createElement("div");
    ui.hint.hidden = true;
    ui.container.replaceChildren(ui.hint, ui.img);
    ui.panel.addEventListener("toggle", onToggle);
    seizu.onState(render);
    seizu.onLanguage(render);
    render();
  });
})();
