// Due date, buyer reference, language of the PDF and QR code format filled in from the selected partner.
// tests/test_prefill.py checks it.
const InvoicePrefill = (() => {
  // The options carry data-due (days, already including the company default; empty when unusable)
  // data-ref, data-lang and data-qr. A value stays automatic, so a change of partner replaces it, until the user edits it.
  function bind({ partner, issue, due, ref, language, qr, quick }, dates) {
    const selected = () => partner.selectedOptions[0].dataset;
    const dueAfter = (days) => (days === "" ? "" : dates.addDays(issue.value || dates.today(), days));

    let dueAuto = due.value === dueAfter(selected().due);
    let refAuto = ref.value === selected().ref;
    let languageAuto = language.value === selected().lang;
    let qrAuto = qr.value === selected().qr;

    due.addEventListener("input", () => (dueAuto = false));
    ref.addEventListener("input", () => (refAuto = false));
    language.addEventListener("input", () => (languageAuto = false));
    qr.addEventListener("input", () => (qrAuto = false));
    quick.forEach((a) => a.addEventListener("click", () => {
      due.value = dueAfter(a.dataset.days);
      dueAuto = false;
    }));
    partner.addEventListener("change", () => {
      // Without usable days the required field stays empty and the user has to fill it in.
      if (dueAuto) due.value = dueAfter(selected().due);
      if (qrAuto) qr.value = selected().qr;
      if (refAuto || !ref.value) {
        ref.value = selected().ref;
        refAuto = true;
      }
      if (languageAuto) language.value = selected().lang;
    });
  }

  return { bind };
})();

if (typeof module !== "undefined") module.exports = InvoicePrefill;
