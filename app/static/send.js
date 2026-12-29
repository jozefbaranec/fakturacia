// Choice of ways to send an invoice: through Peppol, by e-mail or both.
(() => {
  const form = document.querySelector("#send-form");
  const peppol = document.querySelector("#send-peppol");
  const email = document.querySelector("#send-email");
  const button = document.querySelector("#send-button");
  if (!email) return; // another attempt for refused addresses

  InvoiceLanguage.bind({
    language: document.querySelector("#send-language"),
    subject: form.querySelector("[name=subject]"),
    body: form.querySelector("[name=body]"),
  });

  function show() {
    const byPeppol = Boolean(peppol && peppol.checked);
    const fields = document.querySelector("#email-fields");
    fields.disabled = !email.checked;
    fields.hidden = !email.checked;
    button.disabled = !byPeppol && !email.checked;
    for (const el of form.querySelectorAll("[data-with-peppol]")) el.hidden = !byPeppol;
    for (const el of form.querySelectorAll("[data-without-peppol]")) el.hidden = byPeppol;
  }

  form.addEventListener("change", show);
  form.addEventListener("submit", (event) => {
    if (peppol && peppol.checked && !confirm(peppol.dataset.confirm)) return event.preventDefault();
    button.disabled = true; // a second click must not send the e-mail twice
  });
  window.addEventListener("pageshow", show); // also after returning with the Back button
  show();
})();
