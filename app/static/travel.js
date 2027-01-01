// Shows only the parts of the trip form that belong to the chosen transport and vehicle.
(() => {
  const form = document.querySelector("form[data-travel]");
  const { transport, vehicle_id: vehicle, fuel_source: source, starts_at: start } = form.elements;
  const DAYS = 31; // as travel.REFUEL_DAYS
  const special = form.querySelector("[data-special-km]");

  function update() {
    form.querySelector("[data-private-car]").hidden = transport.value !== "private_car";
    if (!vehicle) return;
    const label = vehicle.selectedOptions[0].dataset.special;
    special.hidden = !label;
    if (label) special.querySelector("span").textContent = `Z toho ${label}`;
    form.querySelectorAll("[data-price]").forEach((part) => { part.hidden = part.dataset.price !== source.value; });
    // what is not seen must not be sent, receipts chosen there would be stored
    const refuels = form.querySelector("fieldset.refuels");
    refuels.disabled = refuels.hidden || transport.value !== "private_car";
    let shown = 0;
    form.querySelectorAll("[data-vehicle]").forEach((row) => {
      const box = row.querySelector("input");
      const mine = row.dataset.vehicle === vehicle.value;
      const near = !start.value || Math.abs(new Date(row.dataset.day) - new Date(start.value.slice(0, 10))) <= DAYS * 86400000;
      if (!mine) box.checked = false;
      row.hidden = !(mine && (near || box.checked));
      if (!row.hidden) shown += 1;
    });
    form.querySelector("[data-no-refuels]").hidden = shown > 0;
  }

  // price valid on the day the trip starts
  const box = form.querySelector("[data-price-url]");
  const price = form.elements.fuel_prices;
  let asked = "";
  let filled = null; // what this script put into the field, the user's own price is never replaced
  async function loadPrice() {
    if (!box || transport.value !== "private_car" || source.value !== "statistics" || !vehicle.value || !start.value) return;
    const query = new URLSearchParams({ vozidlo: vehicle.value, den: start.value.slice(0, 10) }).toString();
    if (query === asked) return;
    asked = query;
    const status = box.querySelector("[role=status]");
    status.textContent = "Načítavam cenu zo Štatistického úradu…";
    if (price.value === filled) price.value = ""; // of another day or vehicle
    let found = { error: "Ceny sa nepodarilo načítať. Skús to neskôr alebo cenu zadaj ručne.", options: [], chosen: "" };
    try {
      const response = await fetch(`${box.dataset.priceUrl}?${query}`);
      if (response.ok) found = await response.json();
    } catch { /* the message above */ }
    if (query !== asked) return;
    if (found.error) {
      asked = ""; // choosing the source or the day again tries once more
      status.textContent = `${found.error} `;
      const last = (found.refuels || []).map((r) => [r, form.querySelector(`[name=${r.box}][value="${r.id}"]`)]).find(([, box]) => box);
      if (last) offerRefuel(status, ...last);
      return;
    }
    if (!price.value) price.value = found.chosen;
    if (found.options.some((o) => o.price === price.value)) filled = price.value;
    status.textContent = `Štatistický úrad, ${found.week}: `;
    found.options.forEach((option) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn small";
      button.textContent = `${option.label} ${option.price} €`;
      button.addEventListener("click", () => { price.value = option.price; filled = option.price; });
      status.append(button, " ");
    });
  }

  // The office has no price, the last refuelling before the trip proves it too.
  function offerRefuel(status, { label }, box) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn small";
    button.textContent = `Použiť tankovanie ${label}`;
    button.addEventListener("click", () => {
      source.value = "receipt";
      box.checked = true;
      [source, box].forEach((field) => field.dispatchEvent(new Event("change", { bubbles: true })));
      box.focus();
    });
    status.append(button);
  }

  const route = form.querySelector("[data-route]"); // filled in by travel-route.js
  const PRICED = [transport, source, vehicle, start, route];
  form.addEventListener("change", (event) => {
    update();
    if (PRICED.includes(event.target)) loadPrice();
  });
  update();
  loadPrice();
})();
