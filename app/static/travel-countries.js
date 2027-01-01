// Countries of a trip: rows with the time of entry, the daily rate and the exchange rate. Loaded after travel-route.js.
(() => {
  const form = document.querySelector("form[data-travel]");
  const { country, starts_at: start, ends_at: end } = form.elements;
  const section = form.querySelector("[data-abroad]");
  const list = section.querySelector("[data-stays]");
  const own = new WeakSet(); // exchange rates the user wrote
  const field = (row, name) => row.querySelector(`[name=stay_${name}]`);
  const rows = () => [...list.children];
  const offered = new WeakSet(); // rows added because the destination names more countries
  const month = () => start.value.slice(0, 7);
  let destination = country.value;
  let loadedMonth = month();
  const back = section.querySelector("[name=abroad_to]");
  const addStay = section.querySelector("[data-add-stay]");
  const ownDays = section.querySelector("[data-own-days]");
  const last = new Map([[start, start.value], [end, end.value]]); // what the crossings were last set by
  let dated = false; // one country, but the border was crossed on another day than the trip starts or ends

  // ---------- crossings of the border: with one country only their times are asked, the days are those of the trip ----------

  const clockOf = (input) => input.closest("label").parentElement.querySelector(`[data-clock-of=${input.name}]`);
  const simple = () => rows().length === 1 && !dated;
  const crossings = () => [...rows().map((row) => [field(row, "entered"), start]), [back, end]];

  function shiftDay(moment, days) {
    const day = new Date(`${moment.slice(0, 10)}T00:00Z`);
    day.setUTCDate(day.getUTCDate() + days);
    return `${day.toISOString().slice(0, 10)}${moment.slice(10)}`;
  }

  const near = (a, b) => Math.abs(new Date(a) - new Date(b)) < 12 * 3600000; // farther it is rather a mistake, which the server reports

  // The time on the day of the trip's start or end, over midnight when it only fits so.
  function place(time, edge) {
    const moment = `${edge.value.slice(0, 10)}T${time}`;
    if (edge === start && moment < start.value && end.value) {
      const next = shiftDay(moment, 1);
      if (next <= end.value && near(next, edge.value)) return next;
    }
    if (edge === end && moment > end.value && start.value) {
      const previous = shiftDay(moment, -1);
      if (previous >= start.value && near(previous, edge.value)) return previous;
    }
    return moment;
  }

  function showCrossings() {
    crossings().forEach(([input]) => {
      const label = clockOf(input);
      const clock = label.querySelector("input");
      label.hidden = clock.disabled = !simple();
      input.closest("label").hidden = simple();
      if (input.value && clock !== document.activeElement) clock.value = input.value.slice(11, 16);
      label.querySelector("[data-day]").textContent = input.value.slice(0, 10).split("-").reverse().join(".");
    });
    ownDays.hidden = section.querySelector("[data-days-note]").hidden = !simple();
  }

  function syncCrossings() {
    crossings().forEach(([input, edge]) => {
      if (!edge.value) return;
      const before = last.get(edge);
      if (!input.value) {
        if (edge === start && rows().length > 1) return; // which country was the first is not known
        const time = simple() && clockOf(input).querySelector("input").value;
        input.value = time ? place(time, edge) : edge.value;
      } else if (input.value === before) input.value = edge.value;
      else if (simple()) input.value = place(input.value.slice(11, 16), edge);
      else if (input.value.slice(0, 10) === before.slice(0, 10)) input.value = `${edge.value.slice(0, 10)}${input.value.slice(10)}`;
    });
    last.forEach((_, edge) => { if (edge.value) last.set(edge, edge.value); });
    showCrossings();
  }

  // Saved days that differ from those of the trip stay visible.
  function countCrossings() {
    if (rows().length === 1) {
      dated ||= crossings().some(([input, edge]) => input.value && edge.value && input.value !== place(input.value.slice(11, 16), edge));
    }
    syncCrossings();
  }

  ownDays.addEventListener("click", () => {
    dated = true;
    showCrossings();
    field(rows()[0], "entered").focus();
  });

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
    countCrossings();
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
    syncCrossings();
    if (month() !== loadedMonth) {
      loadedMonth = month();
      rows().forEach(loadExchange);
    }
  });
  form.addEventListener("input", ({ target }) => {
    if (target.name === "stay_exchange") own[target.value ? "add" : "delete"](target);
    const clock = target.closest("[data-clock-of]");
    if (!clock || !target.value) return;
    const [input, edge] = crossings().find(([crossing]) => clockOf(crossing) === clock);
    if (edge.value) input.value = place(target.value, edge);
    showCrossings();
  });

  function addRow(name = "") {
    const first = field(rows()[0], "entered");
    if (rows().length === 1 && first.value === start.value) { // only prefilled, the new country may come before it
      first.value = clockOf(first).querySelector("input").value = "";
    }
    const row = rows().at(-1).cloneNode(true);
    row.querySelectorAll("input, select").forEach((input) => { input.value = ""; });
    field(row, "country").value = name;
    list.append(row);
    setRate(row);
    buttons();
    return row;
  }

  addStay.addEventListener("click", () => field(addRow(), "country").focus());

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
