// List of new trips: shows only the fields that belong to the transport and the country of each one.
(() => {
  document.querySelectorAll("form[data-current] section").forEach((trip) => {
    const transport = trip.querySelector("[name^=transport_]");
    const country = trip.querySelector("[name^=country_]");

    function update() {
      trip.querySelectorAll("[data-of]").forEach((part) => { part.hidden = part.dataset.of !== transport.value; });
      trip.querySelectorAll("[data-abroad]").forEach((part) => { part.hidden = !country.value; });
    }
    trip.addEventListener("change", update);
    update();
  });
})();
