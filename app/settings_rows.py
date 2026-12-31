"""One-line summaries of the collapsed rows on the settings page."""

from __future__ import annotations

from dataclasses import dataclass
from email.utils import parseaddr

from . import invoices
from .peppol import Connection as Postman
from .web import templates

# state of the company at the digital postman → (badge, its level, explanation)
PEPPOL_STATES = {
    "active": ("Firma je pripojená", "ok", "Firma je u poštára aktívna, môže cez neho odosielať aj prijímať."),
    "sending": ("Iba odosielanie", "ok", "Cez tohto poštára môže firma odosielať, prijíma cez iného."),
    "registering": ("Registrácia prebieha", "warn", "Poštár práve zapisuje firmu do siete Peppol. Zvyčajne to trvá sekundy, výnimočne hodiny. Potom over stav znova."),
    "elsewhere": ("Príjem má iný poštár", "warn", "Príjem má ešte iný poštár. Vyžiadaj si od neho migračný kód a vlož ho v portáli nového poštára. Dovtedy faktúry chodia pôvodnému."),
    "rejected": ("Výber treba zopakovať", "err", "Overenie z Finančnej správy nebolo prijaté. Vyber poštára na jej portáli znova."),
    "unverified": ("Čaká na výber poštára", "warn", "Firma ešte nemá tohto poštára vybraného na portáli Finančnej správy. Dovtedy nemôže odosielať ani prijímať. Po výbere over stav znova."),
    "missing": ("Firma u poštára nie je", "warn", "Prístup funguje, ale firmu s týmto DIČ v účte nevidno. Vyber poštára na portáli Finančnej správy. Ak tam firma už je, povoľ k nej prístup API kľúču."),
    "unknown": ("Neznámy stav", "warn", "Poštár vrátil stav, ktorý aplikácia nepozná. Pozri si firmu v jeho portáli."),
}
OFF = "Nepripojené"


@dataclass(frozen=True)
class Row:
    summary: str
    badge: str = ""
    level: str = ""  # ok | warn | err, empty is neutral
    open: bool = False


def _join(*parts: str) -> str:
    return " · ".join(p for p in parts if p)


def _bank(connectors: dict[str, list[tuple]]) -> Row:
    connected = [(bank, c, found) for bank, options in connectors.items() for c, found, _ in options if found]
    if not connected:
        return Row("Platby zatiaľ nahrávaš z výpisu", OFF)
    until = min((found.consent_until for _, _, found in connected if found.consent_until), default="")
    names = _join(*dict.fromkeys(bank for bank, _, _ in connected))
    if stale := [c for _, c, found in connected if found.needs_consent]:
        return Row(names, "Treba nový token" if stale[0].needs_token else "Treba obnoviť súhlas", "warn", True)
    if any(found.error for _, _, found in connected):
        return Row(names, "Načítanie zlyhalo", "err")
    return Row(_join(names, until and f"súhlas platí do {templates.filters['d'](until)}"), "Pripojené", "ok")


def _email(s: dict, gmail_email: str, has_password: bool) -> tuple[Row, str]:
    """Also the address of the sender, empty until e-mails can be sent."""
    if s["email_provider"] == "gmail":
        if not gmail_email:
            return Row("Gmail", "Treba pripojiť", "warn"), ""
        return Row(_join("Gmail", gmail_email), "Pripojené", "ok"), gmail_email
    sender = parseaddr(s["smtp_from"] or s["smtp_user"])[1]
    if not s["smtp_host"]:
        return Row("Bez neho sa faktúry nedajú posielať e-mailom", "Treba nastaviť", "warn"), ""
    summary = _join("Vlastný SMTP", s["smtp_host"], sender)
    if not sender:
        return Row(summary, "Chýba odosielateľ", "warn"), ""
    if s["smtp_user"] and not has_password:
        return Row(summary, "Chýba heslo", "warn"), ""
    return Row(summary, "Nastavené", "ok"), sender


def _peppol(connection: Postman | None, connectors: dict, own_id: str) -> Row:
    if not connection:
        return Row("Elektronické faktúry sa zatiaľ nedajú posielať", OFF)
    postman = connectors[connection.connector]
    label = postman.label + (" (test)" if postman.test else "")
    if connection.participant != own_id:
        return Row(label, "Zmenilo sa DIČ", "warn")
    badge, level, _ = PEPPOL_STATES.get(connection.state, PEPPOL_STATES["unknown"])
    return Row(_join(label, "odosielanie aj príjem" if connection.state == "active" else ""), badge, level)


def _background(background: dict) -> Row:
    if background["enabled"]:
        return Row("Každé 4 hodiny, aj pri zavretej aplikácii · všetky firmy", "Zapnuté", "ok")
    if background["other"]:
        return Row("Kontroluje iná kópia aplikácie · všetky firmy", "Iná kópia", "warn")
    return Row("Iba pri otvorenej aplikácii · všetky firmy", "Vypnuté")


def rows(s: dict, *, next_number: str, has_logo: bool, bank_connectors: dict, gmail_email: str, has_password: bool,
         peppol_connection: Postman | None, peppol_connectors: dict, peppol_id: str, background: dict, ai,
         is_dev: bool, update_checks: bool) -> dict[str, Row]:
    """id of the row → Row. s: the stored settings, not the ones being edited."""
    email, sender = _email(s, gmail_email, has_password)
    company = _join(s["company_name"], s["company_ico"] and f"IČO {s['company_ico']}",
                    f"IČ DPH {s['company_ic_dph']}" if s["company_ic_dph"] else s["company_dic"] and f"DIČ {s['company_dic']}")
    company_ready = s["company_name"] and s["company_ico"]
    texts = "vlastné texty" if s["default_note"] or s["default_footer"] else ""
    try:
        due = f"splatnosť {invoices.default_due_days(s)} dní"
    except invoices.DueDaysError:
        due = ""
    on, off = ("Zapnuté", "ok"), ("Vypnuté", "")
    return {
        "firma": Row(company or "Bez údajov", *(() if company_ready else ("Treba doplniť", "warn"))),
        "banka": Row(_join(s["bank_name"], templates.filters["iban"](s["iban"])) or "Účet, na ktorý ti majú platiť",
                     *(() if s["iban"] else ("Chýba IBAN", "warn"))),
        "platby": _bank(bank_connectors),
        "cislovanie": Row(_join(next_number and f"Ďalšia faktúra {next_number}",
                                due, f"DPH {s['default_vat_rate']} %"),
                          *(() if next_number and due else ("Treba opraviť", "err"))),
        "vzhlad": Row(_join("S logom" if has_logo else "Bez loga", s["issued_by"] and f"vystavuje {s['issued_by']}", texts)),
        "email": email,
        "sprava": Row(_join(s["email_subject"], "slovensky, nemecky, anglicky")),
        "peppol": _peppol(peppol_connection, peppol_connectors, peppol_id),
        "kontrola": _background(background),
        "ai": Row(_join(ai.provider.label, ai.provider.models[ai.model]), "Pripojené", "ok") if ai
        else Row("Bločky z ciest vypĺňaš ručne", OFF),
        "zaloha": Row(f"Denne e-mailom na {sender}") if sender
        else Row("Posiela sa e-mailom, najprv nastav e-mailový účet", "Neposiela sa", "warn"),
        "aktualizacie": Row("Vývojová kópia nové vydania nekontroluje") if is_dev
        else Row("Denná kontrola nových vydaní · všetky firmy", *(on if update_checks else off)),
    }
