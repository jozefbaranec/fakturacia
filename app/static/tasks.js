// Opens the tasks over the current page, so a form being filled in stays as it is.
// Without JavaScript the same link leads to the full page of the tasks.
(() => {
  const link = document.querySelector("header [data-tasks]");
  let dialog, loading = 0;

  const content = () => dialog.querySelector("[data-content]");
  const result = () => dialog.querySelector("[data-result]");

  function fail(text) {
    const box = document.createElement("div");
    box.className = "flash err";
    box.textContent = text;
    result().replaceChildren(box);
  }

  async function get(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) throw new Error(response.status);
    return new DOMParser().parseFromString(await response.text(), "text/html");
  }

  // Replaces the list. Texts that are not saved yet return to their forms, except for the one just saved.
  function show(page, saved) {
    const drafts = [...content().querySelectorAll("textarea")].filter((t) => t.form !== saved && t.value !== t.defaultValue);
    content().replaceChildren(...page.querySelector("[data-tasks-content]").childNodes);
    for (const draft of drafts) {
      const form = [...content().querySelectorAll("form")].find((f) => f.action === draft.form.action);
      if (!form) continue; // the task is deleted or in the other list
      form.elements.text.value = draft.value;
      const details = form.closest("details");
      if (details) details.open = true;
    }
    link.querySelector(".count")?.remove();
    const count = page.querySelector("header [data-tasks] .count");
    if (count) link.append(" ", count);
  }

  async function load(url) {
    const turn = ++loading;
    try {
      const page = await get(url);
      if (turn === loading) show(page); // otherwise something newer was asked for meanwhile
    } catch {
      if (turn === loading) fail("Úlohy sa nepodarilo načítať. Skontroluj, či aplikácia beží.");
    }
  }

  async function submit(form) {
    const turn = ++loading;
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const page = await get(form.action, { method: "POST", body: new URLSearchParams(new FormData(form)) });
      const messages = [...page.querySelectorAll("main > .flash:not(.update)")];
      const failed = messages.some((m) => m.classList.contains("err"));
      if (turn !== loading) return;
      result().replaceChildren(...messages);
      if (page.querySelector("[data-tasks-content]")) show(page, failed ? null : form);
      else await load(link.href); // an undo leads to the history
      dialog.querySelector(form.matches(".task-new") ? ".task-new textarea" : "[data-close]").focus();
      dialog.scrollTop = 0;
    } catch {
      fail("Zmenu sa nepodarilo uložiť. Skontroluj, či aplikácia beží, a skús to znova.");
      dialog.scrollTop = 0;
    } finally {
      button.disabled = false;
    }
  }

  function create() {
    dialog = document.createElement("dialog");
    dialog.className = "side-panel";
    dialog.setAttribute("aria-labelledby", "tasks-title");
    dialog.innerHTML = `<div class="head-row"><h2 id="tasks-title">Úlohy</h2>
      <button type="button" class="btn small" data-close>Zavrieť</button></div><div data-result role="status"></div><div data-content></div>`;
    document.body.append(dialog);
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog || event.target.closest("[data-close]")) return dialog.close();
      const target = event.target.closest("[data-content] a");
      if (!target || event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      result().replaceChildren();
      load(target.href);
    });
    dialog.addEventListener("submit", (event) => {
      if (event.defaultPrevented) return; // deleting was not confirmed
      event.preventDefault();
      submit(event.target);
    });
  }

  link.addEventListener("click", async (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    if (!dialog) create();
    result().replaceChildren();
    dialog.showModal();
    await load(`${link.href}?stav=open`);
    dialog.querySelector(".task-new textarea")?.focus();
  });
})();
