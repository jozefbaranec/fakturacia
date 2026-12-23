// Live company search in public registers (GET /firmy/hladat) with autofill of the form.
// <div class="lookup"> holds input[data-lookup=URL], ul.suggest and .lookup-status.
// data-lookup-fill = JSON {key of a result: form field name}
// data-lookup-reveal = id of an element shown once a company is picked (or [data-lookup-toggle] clicked)
(() => {
  document.querySelectorAll("input[data-lookup]").forEach((input) => {
    const box = input.closest(".lookup");
    const form = input.form;
    const list = box.querySelector(".suggest");
    const status = box.querySelector(".lookup-status");
    const fill = JSON.parse(input.dataset.lookupFill || "{}");
    const reveal = input.dataset.lookupReveal ? document.getElementById(input.dataset.lookupReveal) : null;
    const toggle = form.querySelector("[data-lookup-toggle]");
    const idleText = status.textContent;

    let results = [];
    let active = -1;
    let timer = null;
    let controller = null;
    let lastQuery = "";
    let filled = new Set(); // fields the last pick wrote

    const setStatus = (text, cls = "") => {
      status.textContent = text;
      status.className = "lookup-status" + (cls ? " " + cls : "");
    };

    function searchable(q) {
      const compact = q.replace(/[\s.\-/]/g, "").toUpperCase();
      if (/^[A-Z]{2}\d[0-9A-Z+*]{7,11}$/.test(compact)) return true; // IČ DPH
      if (/^\d+$/.test(compact)) return compact.length >= 6 && compact.length <= 8; // IČO
      return q.length >= 3;
    }

    function close() {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
      active = -1;
    }

    function highlight(i) {
      const items = list.querySelectorAll("li");
      items.forEach((li, j) => li.setAttribute("aria-selected", j === i ? "true" : "false"));
      active = i;
      if (items[i]) {
        input.setAttribute("aria-activedescendant", items[i].id);
        items[i].scrollIntoView({ block: "nearest" });
      }
    }

    function render() {
      list.innerHTML = "";
      results.forEach((c, i) => {
        const li = document.createElement("li");
        li.id = list.id + "-opt-" + i;
        li.setAttribute("role", "option");
        const name = document.createElement("div");
        name.className = "s-name";
        name.textContent = c.name;
        const meta = document.createElement("div");
        meta.className = "s-meta";
        const ids = document.createElement("span");
        ids.className = "s-ico";
        ids.textContent = [c.ico && "IČO " + c.ico, c.ic_dph && "IČ DPH " + c.ic_dph].filter(Boolean).join(" · ");
        meta.append(ids, c.address ? " · " + c.address : "");
        li.append(name, meta);
        li.addEventListener("mousedown", (e) => {
          e.preventDefault(); // keep focus in the input
          pick(i);
        });
        list.appendChild(li);
      });
      list.hidden = results.length === 0;
      input.setAttribute("aria-expanded", results.length ? "true" : "false");
      active = -1;
    }

    async function search(q) {
      if (controller) controller.abort();
      controller = new AbortController();
      lastQuery = q;
      setStatus("Hľadám v registri…", "busy");
      try {
        const r = await fetch(input.dataset.lookup + "?q=" + encodeURIComponent(q), { signal: controller.signal });
        const data = await r.json();
        if (q !== lastQuery) return;
        if (!r.ok) throw new Error(data.error || "Register nie je dostupný");
        results = data.results || [];
        render();
        setStatus(results.length ? `Nájdené: ${results.length}. Vyber firmu zo zoznamu.`
                                 : "Register nenašiel žiadnu aktívnu firmu. Údaje môžeš zadať ručne.");
      } catch (e) {
        if (e.name === "AbortError") return;
        results = [];
        render();
        setStatus(`${e.message}. Údaje môžeš zadať ručne.`, "error");
      }
    }

    function pick(i) {
      const c = results[i];
      if (!c) return;
      const now = new Set();
      Object.entries(fill).forEach(([key, field]) => {
        const el = form.elements[field];
        if (!el) return;
        if (c[key]) {
          el.value = c[key];
          now.add(field);
        } else if (filled.has(field)) {
          el.value = ""; // left over from a previously picked company
        } else return;
        // let other scripts react (e.g. a stale VIES result hides); not the search input itself
        if (el !== input) el.dispatchEvent(new Event("input", { bubbles: true }));
      });
      filled = now;
      if (reveal) reveal.hidden = false;
      if (toggle) toggle.hidden = true;
      close();
      setStatus("Údaje sú doplnené z registra. Skontroluj ich a ulož.");
    }

    input.addEventListener("input", () => {
      clearTimeout(timer);
      const q = input.value.trim();
      if (!searchable(q)) {
        if (controller) controller.abort();
        lastQuery = "";
        results = [];
        close();
        setStatus(idleText);
        return;
      }
      // a name is typed letter by letter: wait longer so the register is not asked for every prefix
      const byNumber = /^([A-Z]{2})?\d/i.test(q.replace(/[\s.\-/]/g, "")); // IČO or IČ DPH
      timer = setTimeout(() => search(q), byNumber ? 350 : 600);
    });

    input.addEventListener("keydown", (e) => {
      if (list.hidden) {
        if (e.key === "ArrowDown" && results.length) {
          list.hidden = false;
          input.setAttribute("aria-expanded", "true");
          highlight(0);
          e.preventDefault();
        }
        return;
      }
      if (e.key === "ArrowDown") highlight((active + 1) % results.length);
      else if (e.key === "ArrowUp") highlight(active <= 0 ? results.length - 1 : active - 1);
      else if (e.key === "Enter" && active >= 0) pick(active);
      else if (e.key === "Escape") close();
      else return;
      e.preventDefault();
    });

    input.addEventListener("blur", close);

    if (toggle && reveal) {
      toggle.addEventListener("click", () => {
        reveal.hidden = false;
        toggle.hidden = true;
        reveal.querySelector("input").focus();
      });
    }
  });
})();
