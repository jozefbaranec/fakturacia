// Chooses more trips in the yearly overview for the same change or for deleting.
(() => {
  const bar = document.querySelector("[data-bulk]");
  if (!bar) return;
  const boxes = [...document.querySelectorAll("[name=trips]")];
  const months = [...document.querySelectorAll("[data-all-trips]")];
  const dialog = document.querySelector("[data-bulk-dialog]");
  const inMonth = (all) => [...all.closest("table").querySelectorAll("[name=trips]")];

  function update() {
    const count = boxes.filter((box) => box.checked).length;
    bar.hidden = !count;
    bar.querySelector("b").textContent = `Označené cesty: ${count}`;
    months.forEach((all) => {
      const mine = inMonth(all);
      const checked = mine.filter((box) => box.checked).length;
      all.checked = checked === mine.length;
      all.indeterminate = checked > 0 && checked < mine.length;
    });
  }

  document.addEventListener("change", ({ target }) => {
    if (months.includes(target)) inMonth(target).forEach((box) => { box.checked = target.checked; });
    if (months.includes(target) || boxes.includes(target)) update();
  });
  bar.querySelector("[data-bulk-clear]").addEventListener("click", () => {
    boxes.forEach((box) => { box.checked = false; });
    update();
  });
  bar.querySelector("[data-bulk-edit]").addEventListener("click", () => dialog.showModal());
  dialog.querySelector("[data-bulk-close]").addEventListener("click", () => dialog.close());
  bar.querySelector("[value=zmazat]").addEventListener("click", (event) => {
    const count = boxes.filter((box) => box.checked).length;
    if (!window.confirm(`Zmazať označené cesty (${count})? Vrátiť sa to dá v Histórii. Doklady so súborom sa vrátia medzi čakajúce bločky.`)) event.preventDefault();
  });
  update(); // the browser may remember the choice
})();
