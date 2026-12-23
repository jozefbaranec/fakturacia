// Starts the update and waits for the restarted server.
(() => {
  const notice = document.getElementById("update");
  const form = notice.querySelector("form");
  const button = form.querySelector("button");
  const status = notice.querySelector("[role=status]");
  const SLOW = 5 * 60 * 1000;

  function show(text, cls) {
    notice.className = `flash ${cls} update`;
    status.textContent = text;
  }

  async function wait(instance) {
    const started = Date.now();
    for (;;) {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      try {
        const response = await fetch("/aktualizacia/stav", { cache: "no-store" });
        // The old server answers too, until it stops.
        if (response.ok && (await response.json()).instance !== instance) return location.assign("/");
      } catch { /* not running yet */ }
      if (Date.now() - started > SLOW) {
        show("Aktualizácia trvá dlhšie než zvyčajne. Ak sa stránka neobnoví, spusti aplikáciu znova. "
          + "Podrobnosti sú v súbore data/fakturacia.log alebo v termináli.", "warn");
      }
    }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!confirm(`Aktualizovať na ${form.elements.tag.value}? Aplikácia uloží zálohu a na chvíľu sa vypne. `
      + "Neuložené zmeny na tejto stránke sa stratia.")) return;
    button.disabled = true;
    try {
      const response = await fetch(form.action, { method: "POST", body: new FormData(form) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail);
      form.hidden = true;
      show("Aktualizujem. Môže to trvať niekoľko minút, stránku nechaj otvorenú.", "warn");
      wait(data.instance);
    } catch (error) {
      button.disabled = false;
      show(error.message || "Aktualizáciu sa nepodarilo spustiť.", "err");
    }
  });
})();
