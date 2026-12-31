// Regular trips: shows the parts that belong to the chosen transport and hides the days once the settings change.
(() => {
  const form = document.querySelector("form[data-plan]");
  const { transport, vehicle_id: vehicle, foreign } = form.elements;
  const special = form.querySelector("[data-special-km]");
  const days = form.querySelector("[data-days]");
  const count = form.querySelector("[data-count]");

  function update() {
    form.querySelector("[data-private-car]").hidden = transport.value !== "private_car";
    form.querySelector("[data-company-car]").hidden = transport.value !== "company_car";
    form.querySelector("[data-abroad]").hidden = !foreign.checked;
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
  update();
})();
