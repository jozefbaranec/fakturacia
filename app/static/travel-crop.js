// Lets the user mark the part of a photo that is kept.
(() => {
  const dialog = document.querySelector("[data-cropper]");
  if (!travelReceipts || !dialog) return;
  const { upload, show } = travelReceipts;
  const view = dialog.querySelector("[data-crop-view]");
  const image = view.querySelector("img");
  const area = view.querySelector(".crop-area");
  const status = dialog.querySelector("[data-crop-status]");
  const buttons = dialog.querySelectorAll("button");
  let button = null;
  let start = null;
  let box = null; // left, top, right, bottom in pixels of the photo

  const receipt = () => button.closest("[data-receipt]").dataset.receipt;
  const address = () => `${upload.action}/${receipt()}`;
  const marked = () => box?.join(",");

  function draw() {
    area.hidden = !box;
    if (!box) return;
    const [left, top, right, bottom] = box;
    area.style.left = `${(left / image.naturalWidth) * 100}%`;
    area.style.top = `${(top / image.naturalHeight) * 100}%`;
    area.style.width = `${((right - left) / image.naturalWidth) * 100}%`;
    area.style.height = `${((bottom - top) / image.naturalHeight) * 100}%`;
  }

  function point(e) {
    const r = image.getBoundingClientRect();
    const inside = (value) => Math.min(1, Math.max(0, value));
    return [Math.round(inside((e.clientX - r.left) / r.width) * image.naturalWidth),
      Math.round(inside((e.clientY - r.top) / r.height) * image.naturalHeight)];
  }

  async function send(crop, query = "") {
    const body = new URLSearchParams({ _csrf: upload.elements._csrf.value, crop });
    const r = await fetch(`${address()}/orezat${query}`, { method: "POST", body });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Orezanie sa nepodarilo uložiť.");
    return r;
  }

  async function save(crop) {
    await send(crop);
    button.dataset.crop = crop;
    button.textContent = crop ? "Upraviť orezanie" : "Orezať";
    button.closest("[data-receipt]").querySelector(".receipt-file img").src = `${address()}?v=${crop}`;
    dialog.close();
  }

  // The window stays open, there may be more receipts on the photo.
  async function saveNew(crop) {
    const r = await send(crop, "?novy=1");
    const [card] = show(await r.text(), receipt(), false);
    card.open = true;
    box = null;
    draw();
    status.textContent = "Nový bloček je uložený. Vyznač ďalší, alebo vyznač pôvodný a ulož jeho orezanie.";
  }

  // One request at a time, a second click would save the same receipt again.
  async function run(action, crop) {
    if (crop === undefined) {
      status.textContent = "Najprv ťahaním vyznač bloček.";
      return;
    }
    buttons.forEach((b) => { b.disabled = true; });
    try {
      await action(crop);
    } catch (e) {
      status.textContent = e.message;
    } finally {
      buttons.forEach((b) => { b.disabled = false; });
    }
  }

  document.querySelector("[data-receipts]").addEventListener("click", (e) => {
    const clicked = e.target.closest("[data-crop]");
    if (!clicked) return;
    button = clicked;
    status.textContent = "";
    box = button.dataset.crop ? button.dataset.crop.split(",").map(Number) : null;
    area.hidden = true;
    image.src = `${address()}?cele=1`;
    dialog.showModal();
    image.decode().then(draw, () => { status.textContent = "Fotku sa nepodarilo načítať."; });
  });
  view.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    view.setPointerCapture(e.pointerId);
    start = point(e);
  });
  view.addEventListener("pointermove", (e) => {
    if (!start) return;
    const [x, y] = point(e);
    box = [Math.min(start[0], x), Math.min(start[1], y), Math.max(start[0], x), Math.max(start[1], y)];
    draw();
  });
  ["pointerup", "pointercancel"].forEach((name) => view.addEventListener(name, () => { start = null; }));
  dialog.querySelector("[data-crop-save]").addEventListener("click", () => run(save, marked()));
  dialog.querySelector("[data-crop-new]").addEventListener("click", () => run(saveNew, marked()));
  dialog.querySelector("[data-crop-whole]").addEventListener("click", () => run(save, ""));
  dialog.querySelector("[data-crop-cancel]").addEventListener("click", () => dialog.close());
})();
