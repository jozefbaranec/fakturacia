// Receipts: shows the fields that belong to the chosen kind and lets AI read new files one after another.
const travelReceipts = (() => {
  const list = document.querySelector("[data-receipts]");
  const upload = document.querySelector("form[data-upload]");
  if (!list || !upload) return null;
  const progress = document.querySelector("[data-progress]");

  function update(form) {
    const fuel = form.elements.kind.value === "fuel";
    const vehicle = form.elements.vehicle_id.value;
    const company = fuel && vehicle.startsWith("car:");
    const refuel = fuel && vehicle !== "" && !company; // a refuelling belongs to the private vehicle, not to a trip
    form.querySelectorAll("[data-fuel]").forEach((part) => { part.hidden = !fuel; });
    form.querySelectorAll("[data-refuel]").forEach((part) => { part.hidden = !refuel; });
    form.querySelector("[data-quantity]").hidden = !refuel && !company;
    form.querySelector("[data-company]").hidden = !company;
    form.querySelectorAll("[data-expense]").forEach((part) => { part.hidden = refuel; });
    let shown = 0;
    form.querySelectorAll("[data-vehicle]").forEach((row) => {
      const mine = row.dataset.vehicle === vehicle;
      row.hidden = !mine;
      if (mine) shown += 1;
      else row.querySelector("input").checked = false;
    });
    form.querySelector("[data-no-trips]").hidden = shown > 0;
  }

  // Loads the page again, so that new receipts get to their month. Not while the user has some of them open.
  function tidy(message, problem = "") {
    if (list.querySelector("[data-receipt][open], [data-pick]:checked")) return false;
    const query = new URLSearchParams({ msg: message });
    if (problem) query.set("err", problem);
    window.location = `${upload.action}?${query}`;
    return true;
  }

  const updateAll = () => list.querySelectorAll("form").forEach(update);

  // Puts cards sent by the server on the page, instead of the card of the given receipt or after it.
  function show(source, id, replace) {
    const part = document.createElement("template");
    part.innerHTML = source;
    const cards = [...part.content.querySelectorAll("[data-receipt]")];
    const old = list.querySelector(`[data-receipt="${id}"]`);
    if (!old) list.prepend(...cards);
    else if (replace) old.replaceWith(...cards);
    else old.after(...cards);
    document.querySelector("[data-empty]").hidden = true;
    cards.forEach((card) => update(card.querySelector("form")));
    return cards;
  }

  // Returns the cards of all receipts found on the file; throws a message for the user.
  async function read(id) {
    const body = new URLSearchParams({ _csrf: upload.elements._csrf.value });
    const r = await fetch(`${upload.action}/${id}/precitat?karta=1`, { method: "POST", body });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Bloček sa nepodarilo prečítať.");
    return show(await r.text(), id, true);
  }

  async function readNew(batch) {
    const ids = [...list.querySelectorAll('[data-state="new"]')].map((card) => card.dataset.receipt)
      .filter((id) => batch.has(id));
    let done = 0;
    let problem = "";
    progress.hidden = !ids.length;
    const next = async () => {
      while (ids.length) {
        const id = ids.shift();
        progress.textContent = `Čítam bločky, zostáva ${ids.length + 1}. Stránku nechaj otvorenú.`;
        try {
          await read(id);
          done += 1;
        } catch (e) {
          problem = e.message;
        }
      }
    };
    await Promise.all([next(), next()]);
    if (!ids.length && !done && !problem) return;
    const message = `Prečítané súbory: ${done}. Skontroluj údaje a potvrď ich.`;
    if (!tidy(message, problem)) progress.textContent = `${message} ${problem}`;
  }

  list.addEventListener("change", (e) => { if (e.target.form) update(e.target.form); });
  list.addEventListener("submit", (e) => {
    const question = e.submitter?.dataset.confirm;
    if (question && !window.confirm(question)) e.preventDefault();
  });
  const bar = document.querySelector("[data-pick-bar]");
  if (bar) {
    const picked = () => [...list.querySelectorAll("[data-pick]:checked")];
    const showBar = () => {
      const ids = picked().map((box) => box.value);
      bar.hidden = !ids.length;
      bar.querySelector("b").textContent = `Vybrané bločky: ${ids.length}`;
      bar.querySelector("a").href = `${bar.dataset.url}?blocky=${ids.join(",")}`;
    };
    list.addEventListener("change", showBar);
    bar.querySelector("button").addEventListener("click", () => {
      picked().forEach((box) => { box.checked = false; });
      showBar();
    });
    showBar(); // the browser may remember the choice
  }
  const ready = document.querySelector("[data-ready]");
  if (ready) {
    const button = ready.querySelector("[data-ready-confirm]");
    document.querySelector("[data-ready-open]").addEventListener("click", () => ready.showModal());
    ready.querySelector("[data-ready-close]").addEventListener("click", () => ready.close());
    const count = () => {
      const chosen = ready.querySelectorAll("input[name=proposal]:checked").length;
      button.textContent = `Potvrdiť vybrané (${chosen})`;
      button.disabled = !chosen;
    };
    ready.addEventListener("change", count);
    count(); // the browser may remember the choice after a reload
  }
  updateAll();
  const url = new URL(window.location);
  if (url.searchParams.has("citat")) {
    const batch = new Set(url.searchParams.get("citat").split(","));
    url.searchParams.delete("citat");
    window.history.replaceState(null, "", url);
    readNew(batch);
  }
  // Loads the page again after a scan, it then reads the new files. Returns that it does.
  function scanned(ids, problem) {
    const query = new URLSearchParams({ msg: `Naskenované strany: ${ids.length}` });
    if (problem) query.set("err", problem);
    if (upload.dataset.ai) query.set("citat", ids.join(","));
    window.location = `${upload.action}?${query}`;
    return true;
  }
  return { upload, read, scanned, show, tidy };
})();
