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

  // Connecting leaves the page, so unsaved settings go along and are saved first.
  for (const form of document.querySelectorAll(".bank-form")) {
    form.addEventListener("formdata", (event) => {
      for (const [key, value] of new FormData(settings)) {
        if (!event.formData.has(key)) event.formData.append(key, value);
      }
    });
  }
})();
