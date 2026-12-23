// Tells the server that this page has unsaved work, so an update waits (see app/updates.py).
(() => {
  const form = document.querySelector("form[data-draft]");
  let started = false;

  function connect() {
    const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/rozpisane`);
    socket.onclose = () => setTimeout(connect, 2000);
  }

  function start() {
    if (started) return;
    started = true;
    connect();
  }

  form.addEventListener("input", start);
  form.addEventListener("change", start);
  form.addEventListener("click", (event) => { if (event.target.closest("button[type=button]")) start(); });
  if (form.dataset.draft === "open") start();
})();
