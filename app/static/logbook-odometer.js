// Odometer at the stops of a trip: until the user writes it, it is halfway between the state before and the next known one.
document.querySelectorAll("[data-odometer]").forEach((box) => {
  const start = box.querySelector("[data-km_start]");
  const end = box.querySelector("[data-km_end]");
  const list = box.querySelector("[data-stops]"); // only in the form of one trip
  const own = new WeakSet(); // fields the user filled in
  const inputs = () => [...box.querySelectorAll("[data-km_there]")];
  const number = (input) => Number(input.value.replace(/\s/g, "").replace(",", ".")) || 0;

  function halves() {
    let before = start.value.trim() ? number(start) : NaN;
    return inputs().map((input, i, all) => {
      if (own.has(input)) return (before = number(input)), input.value;
      const after = number(all.slice(i + 1).find((other) => own.has(other)) || end);
      const half = Math.round((before + after) / 2);
      if (!(half > before && half < after)) return "";
      before = half;
      return String(half);
    });
  }
  function update() {
    const values = halves();
    inputs().forEach((input, i) => { if (!own.has(input)) input.value = values[i]; });
  }

  // after a refused form: what differs from the estimate is the user's
  inputs().forEach((input) => {
    if (input.value && input.value !== halves()[inputs().indexOf(input)]) own.add(input);
  });
  box.addEventListener("input", ({ target }) => {
    if (target.matches("[data-km_there]")) {
      if (target.value.trim()) own.add(target);
      else return own.delete(target); // filled in again when the user leaves the field
    }
    if (target.matches("[data-km_start], [data-km_there], [data-km_end]")) update();
  });
  box.addEventListener("change", update);
  update();
  if (!list) return;

  const add = box.querySelector("[data-add-stop]");
  const buttons = () => {
    const all = list.querySelectorAll("[data-remove-stop]");
    all.forEach((button) => { button.hidden = all.length < 2; });
  };
  add.hidden = false;
  add.addEventListener("click", () => {
    const row = list.lastElementChild.cloneNode(true);
    const date = list.lastElementChild.querySelector("[name=stop_date]").value;
    row.querySelectorAll("input").forEach((input) => { input.value = input.name === "stop_date" ? date : ""; });
    list.append(row);
    buttons();
    update();
    row.querySelector("[name=stop_place]").focus();
  });
  list.addEventListener("click", ({ target }) => {
    if (!target.matches("[data-remove-stop]")) return;
    target.closest("[data-stop]").remove();
    buttons();
    update();
  });
  buttons();
});
