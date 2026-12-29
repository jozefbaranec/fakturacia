// E-mail subject and text follow the language of the PDF. tests/test_languages.py checks it.
const InvoiceLanguage = (() => {
  // The options carry the filled-in templates in data-subject and data-body. A field is replaced
  // only while it holds one of them, so text edited by the user stays.
  function bind({ language, subject, body }) {
    const clean = (text) => text.replace(/\r\n?/g, "\n").trim();

    language.addEventListener("change", () => {
      const chosen = language.selectedOptions[0].dataset;
      for (const [name, field] of [["subject", subject], ["body", body]]) {
        const automatic = [...language.options].some((o) => clean(o.dataset[name]) === clean(field.value));
        if (automatic) field.value = chosen[name];
      }
    });
  }

  return { bind };
})();

if (typeof module !== "undefined") module.exports = InvoiceLanguage;
