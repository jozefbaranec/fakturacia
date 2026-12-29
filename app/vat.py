"""VAT regimes of an invoice: domestic, and supplies to VAT payers in other EU member states.

In the EU regimes the invoice carries no VAT, only the tax base and a statement
required by § 74 of the Slovak VAT Act (art. 226 of Directive 2006/112/EC).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import vies

EU_COUNTRIES = frozenset(
    "AT BE BG CY CZ DE DK EE ES FI FR GR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split()
)
_GERMAN_SPEAKING = {"AT", "DE"}


class PartyError(ValueError):
    """The supplier or the buyer lacks what the regime needs."""


@dataclass(frozen=True)
class Regime:
    label: str
    category: str = ""      # UBL tax category (UNCL5305); empty: derived from the rate
    reason_code: str = ""   # VATEX code
    text: str = ""          # default statement on the invoice
    text_de: str = ""       # its German translation, added for buyers in Austria and Germany
    required: str = ""      # what an edited statement must still contain (regular expression)
    required_hint: str = ""
    text_en: str = ""       # its English translation, already part of the default statement


DOMESTIC = "domestic"
EU_SERVICES = "eu_reverse_charge"
EU_GOODS = "eu_goods_exempt"

REGIMES: dict[str, Regime] = {
    DOMESTIC: Regime("Tuzemsko"),
    EU_SERVICES: Regime(
        "Služby do EÚ – prenesenie daňovej povinnosti", "AE", "VATEX-EU-AE",
        "Prenesenie daňovej povinnosti / Reverse charge",
        "Steuerschuldnerschaft des Leistungsempfängers",
        r"prenesenie\s+daňovej\s+povinnosti", "„prenesenie daňovej povinnosti“",
        "Reverse charge",
    ),
    EU_GOODS: Regime(
        "Tovar do EÚ – oslobodené od dane", "K", "VATEX-EU-IC",
        "Dodanie je oslobodené od dane (čl. 138 ods. 1 smernice 2006/112/ES) / "
        "VAT-exempt intra-Community supply",
        "Steuerfreie innergemeinschaftliche Lieferung",
        r"oslobodené\s+od\s+dane|2006/112|§\s*43\b",
        "„dodanie je oslobodené od dane“ alebo odkaz na § 43 zákona či smernicu 2006/112/ES",
        "VAT-exempt intra-Community supply",
    ),
}


def iso_country(code: str | None) -> str:
    """ISO country code; an empty one means Slovakia and VIES uses EL for Greece."""
    code = (code or "").strip().upper() or "SK"
    return "GR" if code == "EL" else code


def _vat_country(ic_dph: str | None) -> str:
    """ISO country of a VAT number, empty when it has no valid form."""
    try:
        return iso_country(vies.split(ic_dph or "")[0])
    except ValueError:
        return ""


def _other_eu(country: str) -> bool:
    return country in EU_COUNTRIES and country != "SK"


def is_eu_payer(partner) -> bool:
    """Does the partner have a VAT number and an address in another EU member state?"""
    return _other_eu(iso_country(partner["country"])) and _other_eu(_vat_country(partner["ic_dph"]))


def suggest(supplier_ic_dph: str | None, partner) -> str:
    return EU_SERVICES if _vat_country(supplier_ic_dph) and is_eu_payer(partner) else DOMESTIC


def default_text(regime: str, buyer_country: str | None) -> str:
    r = REGIMES[regime]
    if r.text_de and iso_country(buyer_country) in _GERMAN_SPEAKING:
        return f"{r.text} / {r.text_de}"
    return r.text


def in_language(regime: str, text: str, language: str) -> str:
    """The stored statement with its translation. Only for the PDF: the XML carries the stored one."""
    r = REGIMES[regime]
    translation = {"de": r.text_de, "en": r.text_en}.get(language, "")
    if not text or translation.lower() in text.lower():
        return text
    return f"{text} / {translation}"


def custom_text(text: str) -> str:
    """The statement if the user worded it; empty for the automatic ones."""
    automatic = {default_text(regime, country) for regime in REGIMES for country in ("SK", "DE")}
    return "" if text in automatic else text


def check(regime: str, text: str, supplier: dict, buyer: dict, rates) -> str:
    """Validate an invoice in the given regime and return the statement to store with it."""
    if regime not in REGIMES:
        raise ValueError("Neznámy režim DPH.")
    if regime == DOMESTIC:
        return ""
    if not _vat_country(supplier.get("company_ic_dph")):
        raise PartyError("Režim DPH pre EÚ: tvojej firme chýba platné IČ DPH, doplň ho v Nastaveniach.")
    if not _other_eu(iso_country(buyer.get("country"))):
        raise PartyError("Režim DPH pre EÚ: odberateľ musí mať na karte partnera krajinu v EÚ inú ako SK.")
    if not _other_eu(_vat_country(buyer.get("ic_dph"))):
        raise PartyError("Režim DPH pre EÚ: odberateľ musí mať na karte partnera IČ DPH "
                         "z iného členského štátu EÚ, napr. CZ12345678.")
    if any(rates):
        raise ValueError("Režim DPH pre EÚ: všetky položky musia mať sadzbu DPH 0 %.")
    text = custom_text(text.strip()) or default_text(regime, buyer.get("country"))
    r = REGIMES[regime]
    if not re.search(r.required, text, re.IGNORECASE):
        raise ValueError(f"Povinný text musí obsahovať {r.required_hint}.")
    return text
