// Offers waiting receipts for the days of a new trip, fills the trip in from the chosen ones and adds new ones without
// leaving the form. Loaded after travel.js; travel-camera.js and travel-scan.js use what it returns.
const travelReceipts = (() => {
  const form = document.querySelector("form[data-travel]");
  const section = form.querySelector("[data-trip-receipts]");
  const list = section.querySelector("[data-rows]");
  const fuel = form.querySelector("[data-fuel-receipts]"); // missing without a vehicle
  const seen = section.querySelector("[data-seen]");
  const NAMES = ["starts_at", "ends_at", "origin", "destination", "country", "purpose", "transport", "vehicle_id", "fuel_source", "km", "special_km"];
  const DAY = 86400000;
  const fields = NAMES.map((name) => form.elements[name]).filter(Boolean);
  // What was proposed, anything else is written by the user and stays. After an error everything is.
  const proposed = new Map(fields.map((field) => [field, "refused" in section.dataset ? null : field.value]));
  const touched = new WeakSet(); // boxes of the crew and refuellings the user clicked
  const { starts_at: start, ends_at: end, transport, vehicle_id: vehicle } = form.elements;
  const added = new Set(); // ids of receipts added here, shown whatever their day is
  let asked = 0;
  let filling = false;

  const untouched = (field) => field.value === proposed.get(field);
  const boxes = () => [...form.querySelectorAll("[name=receipts]")];
  const chosen = () => boxes().filter((box) => box.checked && !box.matches(":disabled")).map((box) => box.value);

  // keep: what the user has chosen, otherwise as the server says
  function showRows(rows, fuelRows, keep) {
    const old = new Map([...form.querySelectorAll(".trip-receipt")].map((row) => [row.dataset.id, row]));
    const focused = document.activeElement?.closest(".trip-receipt") ? document.activeElement : null;
    const replace = (target, source) => {
      const part = document.createElement("template");
      part.innerHTML = source;
      const found = [...part.content.children];
      found.forEach((row) => {
        const before = old.get(row.dataset.id);
        if (!before) return;
        row.querySelectorAll("input").forEach((input) => {
          const was = before.querySelector(`[name="${input.name}"]`);
          if (!was) return;
          if (input.type === "checkbox") input.checked = keep ? was.checked : input.checked;
          else if (input.type !== "hidden" && was.value !== was.defaultValue) input.value = was.value; // corrected by the user
        });
      });
      target.replaceChildren(...found);
      return found.length;
    };
    list.hidden = !replace(list, rows);
    section.querySelector("[data-no-rows]").hidden = !list.hidden;
    if (fuel) {
      replace(fuel.querySelector("[data-rows]"), fuelRows);
      showFuel();
    }
    if (focused) form.querySelector(`.trip-receipt [name="${focused.name}"]${focused.type === "checkbox" ? `[value="${focused.value}"]` : ""}`)?.focus();
  }

  // Refuellings from other days belong to one vehicle.
  function showFuel() {
    if (!fuel) return;
    const rows = [...fuel.querySelectorAll("[data-fuel-of]")];
    rows.forEach((row) => {
      row.hidden = row.dataset.fuelOf !== vehicle.value;
      if (row.hidden) row.querySelector("[name=receipts]").checked = false;
    });
    fuel.hidden = rows.every((row) => row.hidden);
  }

  function fill({ values, crew, refuels }) {
    const changed = fields.filter((field) => {
      const value = String(values[field.name] ?? "");
      if (!value || !untouched(field) || field.value === value) return false;
      field.value = value;
      proposed.set(field, field.value);
      return true;
    });
    const tick = (name, ids) => form.querySelectorAll(`[name=${name}]`).forEach((box) => {
      if (ids.includes(Number(box.value)) && !touched.has(box)) box.checked = true;
    });
    tick("crew", crew);
    tick("refuels", refuels);
    // the other scripts show the right parts of the form and load prices and rates
    filling = true;
    changed.forEach((field) => field.dispatchEvent(new Event("change", { bubbles: true })));
    filling = false;
    showFuel();
  }

  // whole: choose the trip suggested from these receipts instead of what is chosen in the form
  async function load(refill, ids = chosen(), whole = false) {
    const query = new URLSearchParams({ blocky: ids.join(","), pridane: [...added].join(",") });
    if (whole) query.set("cele", "1");
    else {
      if (start.value) query.set("od", start.value.slice(0, 10));
      if (end.value) query.set("do", end.value.slice(0, 10));
      if (!untouched(start) || !untouched(end)) query.set("vlastne", "1");
    }
    asked += 1;
    const turn = asked;
    let found;
    try {
      const response = await fetch(`${section.dataset.url}?${query}`);
      if (!response.ok) return;
      found = await response.json();
    } catch { return; } // the form works without it
    if (turn !== asked) return;
    showRows(found.rows, found.fuel, !whole && !refill);
    seen.textContent = found.seen;
    seen.hidden = !found.seen;
    if (refill) fill(found);
    const late = section.querySelector("[data-arrival]");
    Object.assign(late.dataset, { arrival: found.arrival, place: found.values.destination || "" });
    late.dispatchEvent(new Event("arrival"));
  }

  form.addEventListener("change", ({ target }) => {
    if (filling) return;
    if (["crew", "refuels"].includes(target.name)) touched.add(target);
    if (target === vehicle) showFuel();
    if (target.name === "receipts") load(true);
    else if (target === start || target === end) load(false);
  });
  showFuel();

  // ---------- new receipts ----------

  const dialog = document.querySelector("[data-add]");
  const upload = dialog.querySelector("form[data-upload]");
  const status = dialog.querySelector("[data-add-status]");
  const progress = section.querySelector("[data-progress]");
  const open = section.querySelector("[data-add-open]");
  let fresh = []; // read since the last tidy: id, kind, day, whether it can be used

  // Returns the cards of all receipts found on the file; throws a message for the user.
  async function read(id) {
    const body = new URLSearchParams({ _csrf: upload.elements._csrf.value });
    const r = await fetch(`${upload.action}/${id}/precitat?karta=1`, { method: "POST", body });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Bloček sa nepodarilo prečítať.");
    const part = document.createElement("template");
    part.innerHTML = await r.text();
    const cards = [...part.content.querySelectorAll("[data-receipt]")];
    fresh.push(...cards.map((card) => ({
      id: card.dataset.receipt, kind: card.querySelector("[name=kind]").value, day: card.querySelector("[name=issued_on]").value,
      ok: card.dataset.state === "read" && card.querySelector("[name=issued_on]").value !== "",
    })));
    return cards;
  }

  // Whether a new receipt belongs to the trip as it is in the form.
  function fits({ kind, day }) {
    const days = kind === "fuel" && transport.value === "private_car" ? 31 : 1; // as travel.REFUEL_DAYS
    return new Date(day) >= new Date(start.value.slice(0, 10)) - days * DAY && new Date(day) - days * DAY <= new Date(end.value.slice(0, 10));
  }

  // Shows the new receipts in the form and chooses those that belong to the trip.
  async function tidy(message, problem = "") {
    const usable = fresh.filter((receipt) => receipt.ok);
    const rest = fresh.length - usable.length;
    fresh = [];
    usable.forEach(({ id }) => added.add(id));
    const ids = chosen();
    const texts = [message, problem];
    if (!upload.dataset.ai) texts.push("Bez AI ich k ceste priradíš na stránke Bločky, až keď ju uložíš.");
    if (rest) texts.push(`Bez prečítaného dátumu: ${rest}. Nájdeš ich na stránke Bločky.`);
    dialog.close();
    progress.textContent = texts.filter(Boolean).join(" ");
    progress.hidden = false;
    if (!usable.length) return;
    if (!ids.length && untouched(start) && untouched(end)) await load(true, [usable[0].id], true);
    else await load(true, [...ids, ...usable.filter(fits).map(({ id }) => id)]);
    section.scrollIntoView({ block: "nearest" });
  }

  async function readAll(ids, message, problem) {
    const left = [...ids];
    const problems = [problem];
    const next = async () => {
      while (left.length) {
        const id = left.shift();
        progress.hidden = false;
        progress.textContent = status.textContent = `Čítam bločky, zostáva ${left.length + 1}. Stránku nechaj otvorenú.`;
        try {
          await read(id);
        } catch (e) {
          problems.push(e.message);
        }
      }
    };
    if (upload.dataset.ai) await Promise.all([next(), next()]);
    await tidy(message, [...new Set(problems)].filter(Boolean).join(" "));
  }

  function scanned(ids, problem) {
    readAll(ids, `Naskenované strany: ${ids.length}.`, problem);
    return false;
  }

  upload.addEventListener("submit", async (event) => {
    event.preventDefault(); // the trip in the form is not saved yet
    const buttons = upload.querySelectorAll("button");
    const body = new FormData(upload);
    buttons.forEach((button) => { button.disabled = true; });
    status.textContent = "Nahrávam…";
    try {
      const r = await fetch(`${upload.action}?kamera=1`, { method: "POST", body });
      const saved = await r.json().catch(() => ({}));
      if (!r.ok || !saved.ids?.length) throw new Error(saved.error || "Súbory sa nepodarilo nahrať.");
      upload.elements.files.value = "";
      await readAll(saved.ids, `Nahraté súbory: ${saved.ids.length}.`, saved.error);
      status.textContent = "";
    } catch (e) {
      status.textContent = e.message;
    } finally {
      buttons.forEach((button) => { button.disabled = false; });
    }
  });
  open.hidden = false;
  open.addEventListener("click", () => {
    status.textContent = "";
    dialog.showModal();
  });
  dialog.querySelector("[data-add-close]").addEventListener("click", () => dialog.close());
  return { upload, read, scanned, tidy };
})();
