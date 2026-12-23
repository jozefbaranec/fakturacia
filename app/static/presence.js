// Tells a server started with --auto-exit that this page is open (see app/autoexit.py).
(() => {
  let socket;

  function connect() {
    if (socket && socket.readyState <= WebSocket.OPEN) return;
    let opened = false;
    const current = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/spojenie`);
    socket = current;
    current.onopen = () => { opened = true; };
    // The first retry is immediate: timers in background tabs may be delayed by a minute.
    current.onclose = () => {
      if (current !== socket) return;
      if (opened) connect();
      else setTimeout(connect, 2000);
    };
  }

  window.addEventListener("pageshow", connect);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) connect(); });
  connect();
})();
