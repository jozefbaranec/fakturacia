// Invoice list: year and search apply on their own. The server renders the filtered page and only
// the summary and the results are swapped, so the search field keeps its focus and cursor.
const invoiceFilters = {
  // form = filter form, tabs = payment status links, update(url, signal) = show the filtered page
  bind(form, tabs, update, delay = 200) {
    let timer = null;
    let controller = null;

    function refresh(wait) {
      clearTimeout(timer);
      if (controller) controller.abort(); // an older answer must not overwrite a newer one
      const params = new URLSearchParams(new FormData(form));
      // a tab opened before the results arrive must already carry the new year and text
      tabs.forEach((tab) => {
        const url = new URL(tab.href);
        url.searchParams.set("year", params.get("year"));
        url.searchParams.set("q", params.get("q"));
        tab.href = url.href;
      });
      timer = setTimeout(() => {
        controller = new AbortController();
        update(`${form.action}?${params}`, controller.signal);
      }, wait);
    }

    form.elements.year.addEventListener("change", () => refresh(0));
    form.elements.q.addEventListener("input", () => refresh(delay));
    form.addEventListener("submit", (e) => { // Enter
      e.preventDefault();
      refresh(0);
    });
  },
};

if (typeof module !== "undefined") module.exports = invoiceFilters; // for tests in Node.js
else {
  const error = document.getElementById("filter-error");
  const parts = ["invoice-stats", "invoice-results"];

  invoiceFilters.bind(
    document.querySelector(".invoice-filters"),
    document.querySelectorAll(".invoice-toolbar .tabs a"),
    async (url, signal) => {
      try {
        const r = await fetch(url, { signal });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const page = new DOMParser().parseFromString(await r.text(), "text/html");
        const fresh = parts.map((id) => page.getElementById(id));
        if (fresh.includes(null)) throw new Error("not an invoice list");
        if (signal.aborted) return;
        parts.forEach((id, i) => document.getElementById(id).replaceWith(fresh[i]));
        history.replaceState(null, "", url); // reload and Back keep the filters
        error.hidden = true;
      } catch (e) {
        if (!signal.aborted) error.hidden = false;
      }
    },
  );
}
