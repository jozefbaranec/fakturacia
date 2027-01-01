// Fills a trip form from the chosen frequent route. Loaded before the script of the form, which then updates it.
(() => {
  const route = document.querySelector("[data-route]");

  // The regular trips have only times, the form of one trip has whole moments whose days stay.
  function setTimes(form, data) {
    [["leaves_at", "starts_at"], ["returns_at", "ends_at"], ["border_out", "stay_entered"], ["border_back", "abroad_to"]].forEach(([key, moment]) => {
      if (!data[key]) return;
      if (form.elements[key]) {
        form.elements[key].value = data[key];
        return;
      }
      const field = form.querySelector(`[name=${moment}]`);
      const day = field.value || form.elements[key === "border_out" ? "starts_at" : "ends_at"].value;
      if (day) field.value = `${day.slice(0, 10)}T${data[key]}`;
    });
  }

  route?.addEventListener("change", () => {
    const { form } = route;
    const data = route.selectedOptions[0].dataset;
    if (!data.origin) return;
    form.elements.origin.value = data.origin;
    form.elements.destination.value = data.destination;
    form.elements.country.value = data.country;
    if (data.purpose) form.elements.purpose.value = data.purpose;
    setTimes(form, data);
    const vehicle = form.elements.vehicle_id;
    if (!vehicle || !data.vehicle_id) return;
    form.elements.transport.value = "private_car";
    vehicle.value = data.vehicle_id;
    form.elements.km.value = data.km;
    form.elements.special_km.value = data.special_km;
    const owner = form.querySelector(`[name=crew][value="${data.owner}"]`);
    if (owner) owner.checked = true; // gets the compensation
  });
})();
