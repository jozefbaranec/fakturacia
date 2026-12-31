// Countries of a trip: rows with the time of entry, the daily rate and the exchange rate. Loaded after travel-route.js.
(() => {
  const form = document.querySelector("form[data-travel]");
  const { country, starts_at: start } = form.elements;
  const section = form.querySelector("[data-abroad]");
  const list = section.querySelector("[data-stays]");
  const own = new WeakSet(); // exchange rates the user wrote
  const field = (row, name) => row.querySelector(`[name=stay_${name}]`);
  const rows = () => [...list.children];
  const offered = new WeakSet(); // rows added because the destination names more countries
  const month = () => start.value.slice(0, 7);
  let destination = country.value;
  let loadedMonth = month();

  function show(row) {
    const currency = field(row, "currency").value || "EUR";
    row.querySelector("[data-rate-label]").textContent = `Stravné na deň v ${currency === "EUR" ? "eurách" : currency}`;
    row.querySelector("[data-exchange]").hidden = currency === "EUR";
    field(row, "exchange").required = currency !== "EUR"; // cannot be sent while the rate is being loaded
  }

  async function loadExchange(row) {
    const input = field(row, "exchange");
    const status = row.querySelector("[role=status]");
    const currency = field(row, "currency").value;
    status.textContent = "";
    if (own.has(input) || !currency || currency === "EUR" || !month()) return;
    input.value = "";
    const query = new URLSearchParams({ mena: currency, den: `${month()}-01` }).toString();
    row.dataset.asked = query;
    status.textContent = "Načítavam kurz Európskej centrálnej banky…";
    let found = { error: "Kurz sa nepodarilo načítať. Skús to neskôr alebo ho zadaj ručne." };
    try {
      const response = await fetch(`${list.dataset.exchangeUrl}?${query}`);
      if (response.ok) found = await response.json();
    } catch { /* the message above */ }
    if (row.dataset.asked !== query) return; // another country or month in the meantime
    status.textContent = found.error || "Kurz ECB platný k prvému dňu mesiaca, v ktorom sa cesta začala.";
    if (!found.error && !input.value) input.value = found.rate;
  }

  function setRate(row) {
    const { rate = "", currency = "" } = field(row, "country").selectedOptions[0].dataset;
    field(row, "rate").value = rate;
    field(row, "currency").value = currency;
    own.delete(field(row, "exchange"));
    field(row, "exchange").value = "";
    row.dataset.asked = "";
    show(row);
    loadExchange(row);
  }

  function buttons() {
    rows().forEach((row) => { row.querySelector("[data-remove-stay]").hidden = rows().length < 2; });
  }

  // the destination is always one of the rows
  function follow(name) {
    if (rows().some((row) => field(row, "country").value === country.value)) return;
    country.value = destination = name;
    update();
  }

  function update() {
    section.hidden = section.disabled = !country.value;
    if (!country.value) return;
    if (!rows().some((row) => field(row, "country").value === country.value)) {
      const row = rows().find((r) => field(r, "country").value === destination) || rows()[0];
      field(row, "country").value = country.value;
      setRate(row);
    }
    destination = country.value;
  }

  form.addEventListener("change", ({ target }) => {
    if (target.name === "stay_country") {
      setRate(target.closest("[data-stay]"));
      if (target.value) follow(target.value);
    }
    update();
    if (month() !== loadedMonth) {
      loadedMonth = month();
      rows().forEach(loadExchange);
    }
  });
  form.addEventListener("input", ({ target }) => {
    if (target.name === "stay_exchange") own[target.value ? "add" : "delete"](target);
  });

  function addRow(name = "") {
    const row = rows().at(-1).cloneNode(true);
    row.querySelectorAll("input, select").forEach((input) => { input.value = ""; });
    field(row, "country").value = name;
    list.append(row);
    setRate(row);
    buttons();
    return row;
  }

  section.querySelector("[data-add-stay]").addEventListener("click", () => field(addRow(), "country").focus());

  // from travel-destination.js, a row where the user wrote the time stays
  form.addEventListener("destination-countries", ({ detail: names }) => {
    const named = (row) => names.includes(field(row, "country").value);
    rows().filter((row) => offered.has(row) && !named(row) && !field(row, "entered").value && field(row, "country").value !== country.value)
      .forEach((row) => row.remove());
    names.filter((name) => !rows().some((row) => field(row, "country").value === name)).forEach((name) => offered.add(addRow(name)));
    buttons();
  });
  list.addEventListener("click", ({ target }) => {
    if (!target.matches("[data-remove-stay]")) return;
    target.closest("[data-stay]").remove();
    follow(rows().map((row) => field(row, "country").value).filter(Boolean).at(-1) || "");
    buttons();
  });

  rows().forEach((row) => {
    if (field(row, "country").value && !field(row, "rate").value) setRate(row);
    else {
      show(row);
      if (!field(row, "exchange").value) loadExchange(row);
    }
  });
  buttons();
  update();
})();
