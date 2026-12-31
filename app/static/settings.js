// Collapsible rows of the settings page and the bar that saves them.
(function () {
  const form = document.querySelector("#settings-form");
  const rows = [...document.querySelectorAll(".setting")];
  const bar = document.querySelector("#save-bar");
  const toggle = document.querySelector("#toggle-rows");
  let leaving = false;

  function changed(field) {
    if (field.form !== form || !field.name || field.type === "hidden") return false;
    if (field.tagName !== "SELECT") return field.value !== field.defaultValue;
    const saved = [...field.options].find((o) => o.defaultSelected) ?? field.options[0];
    return field.selectedOptions[0] !== saved;
  }

  // data-unsaved: the server refused the form and returned it as it was sent
  const unsaved = (row) => "unsaved" in row.dataset
    || [...row.querySelectorAll("input, select, textarea")].some(changed);

  function refresh() {
    const names = [];
    for (const row of rows) {
      const on = unsaved(row);
      row.querySelector(".badge.unsaved").hidden = !on;
      if (on) names.push(row.querySelector("summary > b").textContent);
    }
    bar.hidden = !names.length;
    document.querySelector("#unsaved-names").textContent = names.join(", ");
  }

  document.addEventListener("input", refresh);
  document.addEventListener("change", refresh);
  document.addEventListener("click", () => setTimeout(refresh)); // buttons may fill fields in too
  window.addEventListener("pageshow", () => { leaving = false; refresh(); }); // the browser may restore the fields
  refresh();

  const showToggle = () => { toggle.textContent = rows.some((r) => r.open) ? "Zbaliť všetko" : "Rozbaliť všetko"; };
  toggle.addEventListener("click", () => {
    const open = !rows.some((r) => r.open);
    for (const row of rows) row.open = open;
  });
  for (const row of rows) row.addEventListener("toggle", showToggle);
  showToggle();

  // A link to a row opens it.
  function openLinked() {
    const row = rows.find((r) => "#" + r.id === location.hash);
    if (!row) return;
    row.open = true;
    row.scrollIntoView();
  }
  window.addEventListener("hashchange", openLinked);
  document.addEventListener("click", (event) => { // also when the address already ends with it
    const link = event.target.closest('a[href^="#"]');
    if (link && link.getAttribute("href") === location.hash) openLinked();
  });
  openLinked();

  // The browser cannot point at a wrong field in a collapsed row.
  document.addEventListener("invalid", (event) => {
    const row = event.target.closest(".setting");
    if (row) row.open = true;
  }, true);

  // Saving, and connecting a bank or the postman, takes the changes along. Everything else would lose them.
  document.addEventListener("submit", (event) => {
    const connects = event.target.matches(".bank-form") && !event.submitter?.hasAttribute("formaction");
    if (event.target === form || connects) leaving = true;
  });
  document.querySelector("#discard").addEventListener("click", () => { leaving = true; });
  window.addEventListener("beforeunload", (event) => {
    if (!leaving && rows.some(unsaved)) event.preventDefault();
  });
})();
