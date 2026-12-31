// Offers waiting receipts for the days of a new trip and fills the trip in from the chosen ones. Loaded after travel.js.
(() => {
  const form = document.querySelector("form[data-travel]");
  const section = form.querySelector("[data-trip-receipts]");
  const list = section.querySelector("[data-rows]");
  const seen = section.querySelector("[data-seen]");
  const NAMES = ["starts_at", "ends_at", "origin", "destination", "country", "purpose", "transport", "vehicle_id", "fuel_source", "km", "special_km"];
  const fields = NAMES.map((name) => form.elements[name]).filter(Boolean);
  // What was proposed, anything else is written by the user and stays. After an error everything is.
  const proposed = new Map(fields.map((field) => [field, "refused" in section.dataset ? null : field.value]));
  const touched = new WeakSet(); // boxes of the crew and refuellings the user clicked
  let asked = 0;
  let filling = false;

  const untouched = (field) => field.value === proposed.get(field);
  const chosen = () => [...list.querySelectorAll("[name=receipts]:checked")].map((box) => box.value);

  function showRows(html) {
    const part = document.createElement("template");
    part.innerHTML = html;
    const old = new Map([...list.children].map((row) => [row.dataset.id, row]));
    const focused = list.contains(document.activeElement) ? document.activeElement : null;
    const rows = [...part.content.children];
    rows.forEach((row) => {
      const before = old.get(row.dataset.id);
      if (!before) return;
      row.querySelectorAll("input").forEach((input) => {
        const was = before.querySelector(`[name="${input.name}"]`);
        if (!was) return;
        if (input.type === "checkbox") input.checked = was.checked;
        else if (was.value !== was.defaultValue) input.value = was.value; // corrected by the user
      });
    });
    list.replaceChildren(...rows);
    if (focused) list.querySelector(`[name="${focused.name}"]${focused.type === "checkbox" ? `[value="${focused.value}"]` : ""}`)?.focus();
    section.hidden = rows.length === 0;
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
  }

  async function load(refill) {
    const { starts_at: start, ends_at: end } = form.elements;
    const ids = chosen();
    const query = new URLSearchParams({ blocky: ids.join(",") });
    if (!ids.length || !untouched(start) || !untouched(end)) {
      if (start.value) query.set("od", start.value.slice(0, 10));
      if (end.value) query.set("do", end.value.slice(0, 10));
    }
    const turn = ++asked;
    let found;
    try {
      const response = await fetch(`${section.dataset.url}?${query}`);
      if (!response.ok) return;
      found = await response.json();
    } catch { return; } // the form works without it
    if (turn !== asked) return;
    showRows(found.rows);
    seen.textContent = found.seen;
    seen.hidden = !found.seen;
    if (refill) fill(found);
  }

  form.addEventListener("change", ({ target }) => {
    if (filling) return;
    if (["crew", "refuels"].includes(target.name)) touched.add(target);
    if (target.name === "receipts") load(true);
    else if (["starts_at", "ends_at"].includes(target.name)) load(false);
  });
})();
