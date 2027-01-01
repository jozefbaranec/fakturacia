// Opens the history of changes over the current page and undoes changes without leaving it.
// Without JavaScript the same links and buttons lead to the full page of the history.
(() => {
  const main = document.querySelector("main");
  const link = document.querySelector("header [data-history]");
  const section = document.querySelector("header nav a.on")?.getAttribute("href");
  const query = new URLSearchParams(location.search);
  // A form returned with an error has values that are saved nowhere.
  let edited = !!main.querySelector(".flash.err:not(.update)") && !query.has("err");
  let dialog, shown, loading = 0, undone = false;

  const touch = (event) => { if (event.target.closest?.("form[method=post]")) edited = true; };
  main.addEventListener("input", touch);
  main.addEventListener("change", touch);
  main.addEventListener("click", (event) => { if (event.target.closest("form[method=post] button[type=button]")) edited = true; });

  function flash(kind, text) {
    const box = document.createElement("div");
    box.className = `flash ${kind}`;
    box.setAttribute("role", "status");
    box.textContent = text;
    return box;
  }

  async function get(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) throw new Error(response.status);
    return { url: new URL(response.url), page: new DOMParser().parseFromString(await response.text(), "text/html") };
  }

  // Shows the page as it is after the undo, unless that would lose what the user has filled in.
  async function refresh(result = new URLSearchParams()) {
    if (edited) {
      main.querySelectorAll(".flash.undo, .flash.unsaved").forEach((old) => old.remove());
      const text = result.get("err") || "Zmena je vrátená. Stránka sa neobnovila, aby sa nestratili rozpísané údaje. Uložením zapíšeš hodnoty, ktoré na nej vidíš.";
      main.prepend(flash(`unsaved ${result.has("err") ? "err" : "warn"}`, text));
      scrollTo({ top: 0 });
      return;
    }
    const url = new URL(location.href);
    url.hash = "";
    for (const key of ["msg", "err", "zmena"]) {
      url.searchParams.delete(key);
      if (result.has(key)) url.searchParams.set(key, result.get(key));
    }
    // The undo may have removed the record that this page shows.
    const exists = await fetch(url).then((response) => response.ok, () => false);
    if (!exists && section) url.pathname = section;
    location.replace(url);
  }

  async function undo(form) {
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      return await get(form.action, { method: "POST", body: new URLSearchParams(new FormData(form)) });
    } finally {
      button.disabled = false;
    }
  }

  function create() {
    dialog = document.createElement("dialog");
    dialog.className = "history-panel";
    dialog.setAttribute("aria-labelledby", "history-title");
    dialog.innerHTML = `<div class="head-row"><h2 id="history-title">História zmien</h2>
      <button type="button" class="btn small" data-close>Zavrieť</button></div><div data-result></div><div data-content></div>`;
    document.body.append(dialog);

    dialog.addEventListener("click", async (event) => {
      if (event.target === dialog || event.target.closest("[data-close]")) return dialog.close();
      const target = event.target.closest("[data-content] a");
      if (!target || event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      dialog.querySelector("[data-result]").replaceChildren();
      await load(target.href);
      dialog.scrollTop = 0;
    });
    dialog.addEventListener("submit", async (event) => {
      event.preventDefault();
      const result = dialog.querySelector("[data-result]");
      try {
        const { url, page } = await undo(event.target);
        if (!url.searchParams.has("err")) undone = true;
        result.replaceChildren(...page.querySelectorAll("main > .flash:not(.update)"));
      } catch {
        result.replaceChildren(flash("err", "Zmenu sa nepodarilo vrátiť. Obnov stránku a skús to znova."));
      }
      await load(shown);
      dialog.scrollTop = 0;
    });
    dialog.addEventListener("close", () => {
      if (undone) refresh();
      undone = false;
    });
  }

  async function load(url) {
    const turn = ++loading;
    const content = dialog.querySelector("[data-content]");
    let parts;
    try {
      parts = [...(await get(url)).page.querySelector("[data-history-content]").childNodes];
    } catch {
      parts = [flash("err", "Históriu sa nepodarilo načítať. Skontroluj, či aplikácia beží.")];
    }
    if (turn !== loading) return; // another tab was chosen meanwhile
    shown = url;
    content.replaceChildren(...parts);
  }

  link.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    if (!dialog) create();
    dialog.querySelector("[data-result]").replaceChildren();
    dialog.querySelector("[data-content]").replaceChildren();
    dialog.showModal();
    // Starts with the changes of the part of the application in use.
    load(`${link.href}?oblast=${section ? section.split("/").pop() : ""}`);
  });

  main.addEventListener("submit", async (event) => {
    if (!event.target.matches(".flash.undo form")) return;
    event.preventDefault();
    try {
      await refresh((await undo(event.target)).url.searchParams);
    } catch {
      event.target.closest(".flash").replaceWith(flash("err", "Zmenu sa nepodarilo vrátiť. Obnov stránku a skús to znova."));
    }
  });
})();
