// VAT regime of the invoice: suggested by the partner; EU regimes lock the items at 0 %.
// tests/test_vat_regime.py checks it.
const InvoiceRegime = (() => {
  const DOMESTIC = "domestic";

  // The partner's options carry data-regime (the suggested one). The regime stays automatic, so
  // a change of partner replaces it, until the user picks another one.
  // rates() returns the current VAT selects of the items.
  function bind({ regime, partner, details, hint, rates }, changed) {
    const suggested = () => partner.selectedOptions[0].dataset.regime || DOMESTIC;
    let auto = regime.value === suggested();

    function apply() {
      const eu = regime.value !== DOMESTIC;
      rates().forEach((select) => {
        const options = [...select.options];
        const has = (rate) => options.some((o) => o.value === rate);
        // A disabled select would not be submitted, so only its other options are disabled.
        if (eu && select.dataset.rate === undefined) {
          select.dataset.rate = select.value === "0" ? regime.dataset.defaultRate : select.value;
          select.value = "0";
        } else if (!eu && select.dataset.rate !== undefined) {
          if (has(select.dataset.rate)) select.value = select.dataset.rate;
          delete select.dataset.rate;
        }
        options.forEach((o) => (o.disabled = eu && o.value !== "0"));
      });
      details.hidden = !eu;
      hint.hidden = eu || suggested() === DOMESTIC;
      changed();
    }

    regime.addEventListener("change", () => {
      auto = false;
      apply();
    });
    partner.addEventListener("change", () => {
      if (auto) regime.value = suggested();
      apply();
    });
    apply();
  }

  return { bind };
})();

if (typeof module !== "undefined") module.exports = InvoiceRegime;
