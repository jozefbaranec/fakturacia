// Overenie IČ DPH vo VIES: tlačidlo [data-vies-url] pri poli IČ DPH, výsledok do [data-vies-result].
// data-vies-fill = JSON {kľúč z VIES: názov poľa vo formulári} – tlačidlo "Doplniť" vyplní prázdne polia
// a krajinu podľa prefixu IČ DPH (pri SK aj DIČ); vyplnené meno a adresu neprepisuje.
(function () {
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  const ISO = { EL: "GR" };

  document.querySelectorAll("[data-vies-url]").forEach((btn) => {
    const form = btn.closest("form");
    const input = form.elements[btn.dataset.viesInput];
    const out = form.querySelector("[data-vies-result]");
    const fill = JSON.parse(btn.dataset.viesFill || "{}");

    function show(cls, html) {
      out.className = "vies-result span4 " + cls;
      out.innerHTML = html;
      out.hidden = false;
    }

    input.addEventListener("input", () => { out.hidden = true; });

    btn.addEventListener("click", async () => {
      const value = input.value.trim();
      if (!value) { show("warn", "Najprv vyplň IČ DPH."); input.focus(); return; }
      btn.disabled = true;
      show("", "Overujem vo VIES…");
      let r;
      try {
        const resp = await fetch(btn.dataset.viesUrl + "?ic_dph=" + encodeURIComponent(value));
        r = await resp.json();
      } catch (e) {
        r = { valid: null, error: "Aplikácia neodpovedá: " + e };
      } finally {
        btn.disabled = false;
      }
      if (r.valid === null) { show("warn", "<b>Nepodarilo sa overiť.</b> " + esc(r.error)); return; }
      if (!r.valid) {
        show("bad", "<b>✗ IČ DPH " + esc(r.country + r.number) + " nie je platné</b> – nie je registrované vo VIES (k " + esc(r.checked_at) + ").");
        return;
      }
      // slovenské IČ DPH = "SK" + DIČ
      const values = { name: r.name, street: r.street, zip: r.zip, city: r.city, country: ISO[r.country] || r.country,
                       dic: r.country === "SK" ? r.number : "" };
      // krajinu určuje prefix IČ DPH, prepíše sa aj predvyplnená; ostatné polia len prázdne
      const empty = Object.entries(fill).filter(([k, f]) => {
        const el = form.elements[f];
        if (!values[k] || !el) return false;
        return k === "country" ? el.value.trim().toUpperCase() !== values[k] : !el.value.trim();
      });
      let html = "<b>✓ IČ DPH " + esc(r.country + r.number) + " je platné</b> (VIES, " + esc(r.checked_at) + ")";
      if (r.name || r.address) {
        html += "<div class=\"vies-data\">" + esc(r.name) + (r.address ? "<br>" + esc(r.address).replace(/\n/g, ", ") : "") + "</div>";
      }
      if (empty.length) html += "<button type=\"button\" class=\"btn small\" data-vies-apply>Doplniť údaje z VIES</button>";
      show("ok", html);
      const apply = out.querySelector("[data-vies-apply]");
      if (apply) apply.addEventListener("click", () => {
        empty.forEach(([k, f]) => { form.elements[f].value = values[k]; });
        apply.remove();
      });
    });
  });
})();
