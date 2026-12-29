// Invoice form: add/remove rows, live totals (amounts.js), partner defaults (prefill.js),
// VAT regime (regime.js).
(() => {
  const tbody = document.querySelector("#items tbody");
  const totalsEl = document.getElementById("totals");
  const advance = document.querySelector("[name=advance_amount]");
  const regime = document.getElementById("regime");
  const currency = document.querySelector("[name=currency]").value;
  const currencyLabel = currency === "EUR" ? "€" : (/^[A-Z]{3}$/.test(currency) ? currency : "");
  const fmt = (cents) =>
    cents === null ? "–" : InvoiceAmounts.formatCents(cents) + (currencyLabel ? " " + currencyLabel : "");

  function recalc() {
    const trs = [...tbody.querySelectorAll("tr")];
    const value = (tr, name) => tr.querySelector(`[name=${name}]`).value;
    const rows = trs.map((tr) => {
      const price = value(tr, "price");
      // The server ignores rows without a description and price.
      const ignored = !price.trim() && !value(tr, "desc").trim();
      return { qty: ignored ? "" : value(tr, "qty"), price, vat: value(tr, "vat") };
    });
    const { valid, lines, groups, net, gross } = InvoiceAmounts.compute(rows);
    trs.forEach((tr, i) => {
      tr.querySelector(".line-total").textContent = rows[i].price.trim() || lines[i] === null ? fmt(lines[i]) : "";
    });

    const row = (label, cents, cls = "") =>
      `<div class="${cls}"><span>${label}</span><span>${fmt(valid ? cents : null)}</span></div>`;
    const prepaid = InvoiceAmounts.parseCents(advance.value);
    const withoutVat = regime.value !== "domestic";
    let html = (withoutVat ? [] : groups).map((g) => {
      const rate = InvoiceAmounts.formatRate(g.rate);
      return row(`Základ ${rate} %`, g.base) + row(`DPH ${rate} %`, g.vat);
    }).join("") + row("Spolu bez DPH", net);
    if (prepaid !== 0n) {
      if (!withoutVat) html += row("Spolu s DPH", gross);
      html += row("Odpočet zálohy", prepaid);
    }
    totalsEl.innerHTML = html + row("Spolu na úhradu", prepaid === null ? null : gross - prepaid, "grand");
  }

  function autosize(t) {
    t.style.height = "auto";
    t.style.height = t.scrollHeight + "px";
  }

  document.getElementById("add").addEventListener("click", () => {
    const last = tbody.querySelector("tr:last-child");
    const tr = last.cloneNode(true);
    tr.querySelectorAll(".field-error").forEach((el) => el.remove());
    tr.querySelectorAll("[aria-invalid]").forEach((el) => {
      el.removeAttribute("aria-invalid");
      el.removeAttribute("aria-describedby");
    });
    tr.querySelectorAll("input, textarea").forEach((el) => (el.value = el.name === "qty" ? "1" : ""));
    tr.querySelector("[name=vat]").value = last.querySelector("[name=vat]").value;
    tbody.appendChild(tr);
    tr.querySelector("textarea").focus();
    recalc();
  });

  tbody.addEventListener("click", (e) => {
    if (!e.target.classList.contains("del")) return;
    const rows = tbody.querySelectorAll("tr");
    if (rows.length > 1) e.target.closest("tr").remove();
    else rows[0].querySelectorAll("input, textarea").forEach((el) => (el.value = ""));
    recalc();
  });
  tbody.addEventListener("input", (e) => {
    if (e.target.tagName === "TEXTAREA") autosize(e.target);
    recalc();
  });
  tbody.addEventListener("change", recalc);
  advance.addEventListener("input", recalc);
  tbody.querySelectorAll("textarea").forEach(autosize);

  InvoicePrefill.bind({
    partner: document.getElementById("partner"),
    issue: document.getElementById("issue"),
    due: document.getElementById("due"),
    ref: document.getElementById("bref"),
    qr: document.getElementById("qr-code"),
    language: document.getElementById("language"),
    quick: document.querySelectorAll(".quick a"),
  }, InvoiceDates);

  InvoiceRegime.bind({
    regime,
    partner: document.getElementById("partner"),
    details: document.getElementById("regime-details"),
    hint: document.getElementById("regime-hint"),
    rates: () => tbody.querySelectorAll("[name=vat]"),
  }, recalc);
})();
