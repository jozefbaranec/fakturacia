(function () {
  const select = document.querySelector("#bank-select");
  const other = document.querySelector("#bank-other");
  const name = other.querySelector("input");
  const settings = document.querySelector("#settings-form");

  function showBank() {
    const option = select.selectedOptions[0];
    other.hidden = !("other" in option.dataset);
    for (const connection of document.querySelectorAll("[data-connection]")) {
      // a connected bank stays reachable, so that it can be disconnected
      connection.hidden = connection.dataset.connection !== option.dataset.bank && !("connected" in connection.dataset);
    }
    document.querySelector("#bank-unsupported").hidden = Boolean(document.querySelector("[data-connection]:not([hidden])"));
  }

  select.addEventListener("change", () => {
    name.value = select.value;
    showBank();
    if (!other.hidden) name.focus();
  });
  showBank();

  for (const connection of document.querySelectorAll("[data-connection]")) {
    const radios = connection.querySelectorAll(".bank-environments input");
    const showEnvironment = () => {
      const chosen = connection.querySelector(".bank-environments input:checked");
      for (const part of connection.querySelectorAll("[data-environment]")) {
        part.hidden = Boolean(chosen) && part.dataset.environment !== chosen.value;
      }
    };
    radios.forEach((radio) => radio.addEventListener("change", showEnvironment));
    showEnvironment();
  }

  // The guide and the saved secret belong to the chosen environment of the digital postman.
  const postmen = document.querySelectorAll(".peppol-environments input");
  const secret = document.querySelector("[data-saved-for]");
  const showPostman = () => {
    const chosen = document.querySelector(".peppol-environments input:checked");
    if (!chosen) return;
    for (const guide of document.querySelectorAll("[data-peppol-guide]")) {
      guide.hidden = guide.dataset.peppolGuide !== chosen.value;
    }
    secret.placeholder = secret.dataset.savedFor === chosen.value ? "uložené" : "vpt_…";
  };
  postmen.forEach((radio) => radio.addEventListener("change", showPostman));
  window.addEventListener("pageshow", showPostman); // the browser may restore the choice
  showPostman();

  // Connecting leaves the page, so unsaved settings go along and are saved first.
  for (const form of document.querySelectorAll(".bank-form")) {
    form.addEventListener("formdata", (event) => {
      for (const [key, value] of new FormData(settings)) {
        if (!event.formData.has(key)) event.formData.append(key, value);
      }
    });
  }
})();
