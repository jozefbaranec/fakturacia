// Due date, buyer reference and language of the PDF filled in from the selected partner. tests/test_prefill.py checks it.
const InvoicePrefill = (() => {
  // The options carry data-due (days, already including the company default; empty when unusable)
  // data-ref and data-lang. A value stays automatic, so a change of partner replaces it, until the user edits it.
  function bind({ partner, issue, due, ref, language, quick }, dates) {
    const selected = () => partner.selectedOptions[0].dataset;
    const dueAfter = (days) => (days === "" ? "" : dates.addDays(issue.value || dates.today(), days));

    let dueAuto = due.value === dueAfter(selected().due);
    let refAuto = ref.value === selected().ref;
    let languageAuto = language.value === selected().lang;

    due.addEventListener("input", () => (dueAuto = false));
    ref.addEventListener("input", () => (refAuto = false));
    language.addEventListener("input", () => (languageAuto = false));
    quick.forEach((a) => a.addEventListener("click", () => {
      due.value = dueAfter(a.dataset.days);
      dueAuto = false;
    }));
    partner.addEventListener("change", () => {
      // Without usable days the required field stays empty and the user has to fill it in.
      if (dueAuto) due.value = dueAfter(selected().due);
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
