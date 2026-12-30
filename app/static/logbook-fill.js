// Table with the odometer of many trips: kilometres of every trip and the same times for all of them.
(() => {
  const form = document.querySelector("form[data-fill]");
  if (!form) return;
  const rows = [...form.querySelectorAll(".fill-row")];
  const number = (row, key) => Number(row.querySelector(`[data-${key}]`).value.replace(/\s/g, "")) || 0;

  function update() {
    rows.forEach((row) => {
      const km = (number(row, "km_end") || number(row, "km_there")) - number(row, "km_start");
      row.querySelector("[data-km]").textContent = number(row, "km_start") && km > 0 ? `${km} km` : "";
    });
  }
  const copy = form.querySelector("[data-copy-times]");
  copy.hidden = rows.length < 2;
  copy.addEventListener("click", () => {
    ["arrived", "left"].forEach((key) => {
      const first = rows[0].querySelector(`[data-${key}]`).value;
      rows.slice(1).forEach((row) => {
        const input = row.querySelector(`[data-${key}]`);
        if (!input.value) input.value = first; // the user's own time stays
      });
    });
  });
  form.addEventListener("input", update);
  update();
})();
