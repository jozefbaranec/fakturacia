// Yearly overview of trips: one button opens or closes all months that have trips.
(() => {
  const button = document.querySelector("[data-toggle-months]");
  if (!button) return;
  const months = [...document.querySelectorAll("details.month:not(.empty-month)")];
  const allOpen = () => months.every((m) => m.open);

  function label() {
    button.hidden = !months.length;
    button.textContent = allOpen() ? "Zbaliť všetky" : "Rozbaliť všetky";
  }

  button.addEventListener("click", () => {
    const open = !allOpen();
    months.forEach((m) => { m.open = open; });
  });
  months.forEach((m) => m.addEventListener("toggle", label));
  label();
  document.querySelector("[data-requested]")?.scrollIntoView({ block: "start" });
})();
