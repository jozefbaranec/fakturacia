// While a title is being typed, lists the open issues that share a word with it.
(() => {
  const title = document.querySelector("#feedback [name=title]");
  const box = document.getElementById("similar");
  const list = box.querySelector("ul");

  // Slovak words change their endings: banky, banku; faktúra, faktúr.
  const stems = (text) => new Set(
    (text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().match(/[\p{L}\d]{4,}/gu) ?? [])
      .map((word) => word.slice(0, Math.min(5, word.length - 1))));

  const issues = [...document.querySelectorAll("#issues a.issue")].map((link) => ({ link, stems: stems(link.textContent) }));

  function update() {
    const typed = stems(title.value);
    const found = issues
      .map(({ link, stems }) => ({ link, shared: [...typed].filter((stem) => stems.has(stem)).length }))
      .filter(({ shared }) => shared)
      .sort((a, b) => b.shared - a.shared)
      .slice(0, 5);
    // Replaced only when it changes, so screen readers do not repeat it after every key.
    const key = found.map(({ link }) => link.href).join(" ");
    if (key === list.dataset.key) return;
    list.dataset.key = key;
    list.replaceChildren(...found.map(({ link }) => {
      const item = document.createElement("li");
      const copy = link.cloneNode(true);
      copy.removeAttribute("class");
      item.append(copy);
      return item;
    }));
    box.hidden = !found.length;
  }

  title.addEventListener("input", update);
  update();
})();
