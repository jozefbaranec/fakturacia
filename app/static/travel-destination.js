// Chooses the countries of a trip from its destination. What the user has chosen stays.
(() => {
  const form = document.querySelector("form[data-destination-url]");
  const { country, destination } = form.elements;
  const route = form.querySelector("[data-route]");
  let own = false;
  let filled = null; // what this script has chosen
  let asked = 0;

  async function choose() {
    asked += 1;
    const turn = asked;
    let found;
    try {
      const response = await fetch(`${form.dataset.destinationUrl}?${new URLSearchParams({ kam: destination.value })}`);
      if (!response.ok) return;
      found = (await response.json()).countries;
    } catch { return; } // the country can be chosen by hand
    if (turn !== asked || own) return;
    if (!found.length && country.value !== filled) return;
    const chosen = found.includes(country.value) ? country.value : found[0] || "";
    if (country.value !== chosen) {
      country.value = chosen;
      country.dispatchEvent(new Event("change", { bubbles: true }));
    }
    filled = chosen;
    form.dispatchEvent(new CustomEvent("destination-countries", { detail: found }));
  }

  form.addEventListener("change", (event) => {
    if (event.target === country && event.isTrusted) own = true;
    if (event.target === destination && event.isTrusted && !own) choose();
    if (route && event.target === route) { // travel-route.js has already filled it in
      own = false;
      asked += 1;
      if (!country.value) choose();
    }
  });
})();
