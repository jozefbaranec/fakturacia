// Regular trips: shows the parts that belong to the chosen transport and hides the days once the settings change.
(() => {
  const form = document.querySelector("form[data-plan]");
  const { transport, vehicle_id: vehicle, country, abroad_rate: rate } = form.elements;
  const special = form.querySelector("[data-special-km]");
  const days = form.querySelector("[data-days]");
  const count = form.querySelector("[data-count]");

  let shown = country.value;

  function updateCountry() {
    const abroad = form.querySelector("[data-abroad]");
    abroad.hidden = abroad.disabled = !country.value;
    const { rate: usual = "", currency = "EUR" } = country.selectedOptions[0].dataset;
    abroad.querySelector("[data-rate-label]").textContent = `Stravné na deň v ${currency === "EUR" ? "eurách" : currency}`;
    if (country.value !== shown || !rate.value) rate.value = usual;
    shown = country.value;
  }

  function update() {
    updateCountry();
    form.querySelector("[data-private-car]").hidden = transport.value !== "private_car";
    form.querySelector("[data-company-car]").hidden = transport.value !== "company_car";
    if (vehicle) {
      const label = vehicle.selectedOptions[0].dataset.special;
      special.hidden = !label;
      if (label) special.querySelector("span").textContent = `Z toho ${label}`;
    }
    if (count) count.textContent = form.querySelectorAll("[name=days]:checked, [name=extras]:checked").length;
  }
  form.addEventListener("change", (event) => {
    if (days && !days.contains(event.target)) days.hidden = true;
    update();
  });
  form.addEventListener("input", ({ target }) => {
    if (!target.name.startsWith("price_")) return;
    const label = form.querySelector(`[data-refuel="${target.name.slice(6)}"]`);
    if (label) label.hidden = target.value !== target.defaultValue; // the user's own price is not from the refuelling
  });
  update();
})();
