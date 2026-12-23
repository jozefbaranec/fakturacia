(function () {
  const provider = document.querySelector("#email-provider");
  const providerFields = document.querySelectorAll("[data-email-provider]");

  function showProviderFields() {
    for (const field of providerFields) {
      field.hidden = field.dataset.emailProvider !== provider.value;
    }
  }

  provider.addEventListener("change", showProviderFields);
  showProviderFields();

  // Without leaving the page, so unsaved changes in the settings form survive.
  async function post(url, body, button, result, pending, failed) {
    button.disabled = true;
    result.hidden = false;
    result.className = "flash warn";
    result.textContent = pending;
    try {
      const response = await fetch(url, { method: "POST", body });
      const data = await response.json();
      result.className = response.ok ? "flash ok" : "flash err";
      result.textContent = response.ok ? data.message : (typeof data.detail === "string" ? data.detail : failed);
      if (response.ok && data.link) {
        const link = document.createElement("a");
        link.href = data.link.url;
        link.textContent = data.link.text;
        link.target = "_blank";  // keeps unsaved changes in the settings form
        result.append(" ", link);
      }
    } catch {
      result.className = "flash err";
      result.textContent = failed;
    } finally {
      button.disabled = false;
    }
  }

  const backupForm = document.querySelector("#backup-form");
  backupForm.addEventListener("submit", (event) => {
    event.preventDefault();
    post(backupForm.action, new FormData(backupForm), document.querySelector("#backup-now"),
      document.querySelector("#backup-result"), "Odosielam zálohu…", "Zálohu sa nepodarilo odoslať.");
  });

  const checkForm = document.querySelector("#update-check-form");
  checkForm.addEventListener("submit", (event) => {
    event.preventDefault();
    post(checkForm.action, new FormData(checkForm), document.querySelector("#update-check"),
      document.querySelector("#update-check-result"), "Zisťujem nové vydanie…", "Nové vydanie sa nepodarilo zistiť.");
  });

  const openTest = document.querySelector("#test-email-open");
  const dialog = document.querySelector("#test-email-dialog");
  const testForm = dialog.querySelector("form");
  const recipient = testForm.elements.to;
  const result = document.querySelector("#test-email-result");
  const field = (name) => provider.form.elements.namedItem(name).value.trim();

  openTest.addEventListener("click", () => {
    const sender = provider.value === "gmail" ? openTest.dataset.gmailEmail : field("smtp_from");
    const address = sender.match(/<([^>]+)>/)?.[1].trim() ?? sender;
    recipient.value = address || field("company_email");
    dialog.showModal();
  });
  document.querySelector("#test-email-cancel").addEventListener("click", () => dialog.close());

  testForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const values = new FormData(testForm);  // recipient and CSRF token
    for (const name of ["email_provider", "company_name", "smtp_host", "smtp_port", "smtp_security", "smtp_user", "smtp_from"]) {
      values.set(name, field(name));
    }
    dialog.close();
    post(testForm.dataset.url, values, openTest, result,
      "Odosielam testovací e-mail…", "Testovací e-mail sa nepodarilo odoslať.");
  });
})();
