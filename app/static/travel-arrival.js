// Warns when a trip starts too late for the first receipt from its destination, as receipts.hurry does.
// data-arrival: that moment, data-place: the town, data-start, data-km: names of the fields, data-day: when the start is only a time.
(() => {
  const FASTEST = 130; // km/h, as receipts.FASTEST
  const plain = (text) => text.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().trim();

  document.querySelectorAll("[data-arrival]").forEach((note) => {
    const { form } = note.closest("form").elements[note.dataset.start];
    function update() {
      const { arrival, place, day, start, km } = note.dataset;
      const { transport, destination } = form.elements;
      const clock = form.elements[start].value;
      const begins = day && clock ? `${day}T${clock}` : clock;
      const elsewhere = !day && plain(destination.value) !== plain(place || "");
      const length = day || transport.value === "private_car" ? Number((form.elements[km]?.value || "").replace(/\s/g, "").replace(",", ".")) || 0 : 0;
      const late = arrival && begins && !elsewhere && new Date(arrival) - new Date(begins) <= (length / 2 / FASTEST) * 3600000;
      note.hidden = !late;
      if (!late) return;
      const [date, time] = arrival.split("T");
      note.textContent = `Odchod o ${begins.slice(11, 16)} je neskoro: podľa bločku si bol v cieli už ${date.split("-").reverse().join(".")} o ${time}.`;
    }
    form.addEventListener("input", update);
    form.addEventListener("change", update);
    note.addEventListener("arrival", update);
    update();
  });
})();
