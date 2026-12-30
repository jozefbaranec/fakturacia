// Scans receipts with a scanner connected to the computer. The pages are then read like any uploaded file.
(() => {
  const dialog = document.querySelector("[data-scan]");
  if (!travelReceipts || !dialog) return;
  const { upload } = travelReceipts;
  const devices = dialog.querySelector("[data-scan-device]");
  const status = dialog.querySelector("[data-scan-status]");
  const start = dialog.querySelector("[data-scan-start]");
  const search = dialog.querySelector("[data-scan-search]");
  const close = dialog.querySelector("[data-scan-close]");
  let scanning = false;

  async function ask(options) {
    const r = await fetch(dialog.dataset.url, options);
    const answer = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(answer.error || "Skener neodpovedá.");
    return answer;
  }

  async function find() {
    search.disabled = start.disabled = devices.disabled = true;
    status.textContent = "Hľadám skenery…";
    try {
      const { scanners } = await ask();
      const last = localStorage.getItem("skener");
      devices.replaceChildren(...scanners.map((s) => new Option(s.name, s.id, false, s.id === last)));
      start.disabled = devices.disabled = !scanners.length;
      status.textContent = scanners.length ? "" : "Žiadny skener sa nenašiel. Zapni ho a skontroluj kábel alebo sieť.";
    } catch (e) {
      status.textContent = e.message;
    }
    search.disabled = false;
  }

  start.addEventListener("click", async () => {
    scanning = true;
    start.disabled = search.disabled = devices.disabled = close.disabled = true;
    status.textContent = "Skenujem…";
    localStorage.setItem("skener", devices.value);
    try {
      const body = new URLSearchParams({ _csrf: upload.elements._csrf.value, payer: upload.elements.payer.value, scanner: devices.value });
      const { ids, error } = await ask({ method: "POST", body });
      if (!ids.length) throw new Error(error);
      const query = new URLSearchParams({ msg: `Naskenované strany: ${ids.length}` });
      if (error) query.set("err", error);
      if (upload.dataset.ai) query.set("citat", "1"); // the page reads them after it loads
      window.location = `${upload.action}?${query}`;
      return;
    } catch (e) {
      status.textContent = e.message;
    }
    scanning = false;
    start.disabled = search.disabled = devices.disabled = close.disabled = false;
  });
  search.addEventListener("click", find);
  close.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", (e) => { if (scanning) e.preventDefault(); });
  document.querySelector("[data-scan-open]").addEventListener("click", () => {
    if (!upload.elements.payer.reportValidity()) return;
    dialog.showModal();
    find();
  });
})();
