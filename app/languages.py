"""Languages of the invoice PDF and of the e-mail it is sent with.

The Slovak texts written in the template are the keys of the translations. The XML does not
depend on the language, and what the user has written on the invoice is never translated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from . import vat
from .calc import fmt_money, fmt_num, fmt_price, fmt_unit_price, money

DEFAULT = "sk"

_DE = {
    "Faktúra": "Rechnung",
    "č.": "Nr.",
    "Daňový doklad": "Steuerbeleg",
    "Strana": "Seite",
    "Logo dodávateľa": "Logo des Lieferanten",
    "Dodávateľ": "Lieferant",
    "Odberateľ": "Kunde",
    "IČO": "Firmennr. (IČO)",
    "DIČ": "Steuernr. (DIČ)",
    "IČ DPH": "USt-IdNr. (IČ DPH)",
    "Dátum vystavenia": "Rechnungsdatum",
    "Dátum dodania": "Lieferdatum",
    "Dátum splatnosti": "Fälligkeitsdatum",
    "Objednávka": "Bestellung",
    "Referencia": "Referenz",
    "Forma úhrady": "Zahlungsart",
    "prevodný príkaz": "Überweisung",
    "Banka": "Bank",
    "Variabilný symbol": "Zahlungsref. (VS)",
    "Konštantný symbol": "Konst. Symbol (KS)",
    "Suma na úhradu": "Zahlbetrag",
    "Popis": "Beschreibung",
    "Množstvo": "Menge",
    "MJ": "Einheit",
    "Cena/MJ": "Einzelpreis",
    "Spolu": "Gesamt",
    "DPH": "USt.",
    "Bez DPH": "Netto",
    "Sadzba DPH": "USt.-Satz",
    "Základ dane": "Nettobetrag",
    "Spolu bez DPH": "Summe netto",
    "Spolu s DPH": "Summe brutto",
    "Odpočet zálohy": "Abzüglich Anzahlung",
    "Na úhradu": "Zu zahlen",
    "Vystavil": "Ausgestellt von",
    "QR kód PAY by square s platobnými údajmi": "QR-Code PAY by square mit Zahlungsdaten",
    "Európsky QR kód (EPC) s platobnými údajmi": "Europäischer QR-Code (EPC) mit Zahlungsdaten",
    "Faktúra vo formáte UBL 2.1 (EN 16931 / Peppol BIS Billing 3.0)":
        "Rechnung im Format UBL 2.1 (EN 16931 / Peppol BIS Billing 3.0)",
}
_DE_UNITS = {"ks": "Stk.", "hod": "Std.", "deň": "Tag", "mes": "Monat", "rok": "Jahr", "bal": "Pkg.",
             "súb": "Satz", "paušál": "pauschal"}

_EN = {
    "Faktúra": "Invoice",
    "č.": "No.",
    "Daňový doklad": "Tax document",
    "Strana": "Page",
    "Logo dodávateľa": "Supplier logo",
    "Dodávateľ": "Supplier",
    "Odberateľ": "Customer",
    "IČO": "Company ID (IČO)",
    "DIČ": "Tax ID (DIČ)",
    "IČ DPH": "VAT ID (IČ DPH)",
    "Dátum vystavenia": "Issue date",
    "Dátum dodania": "Date of supply",
    "Dátum splatnosti": "Due date",
    "Objednávka": "Order",
    "Referencia": "Reference",
    "Forma úhrady": "Payment method",
    "prevodný príkaz": "bank transfer",
    "Banka": "Bank",
    "Variabilný symbol": "Payment ref. (VS)",
    "Konštantný symbol": "Const. symbol (KS)",
    "Suma na úhradu": "Amount due",
    "Popis": "Description",
    "Množstvo": "Quantity",
    "MJ": "Unit",
    "Cena/MJ": "Unit price",
    "Spolu": "Total",
    "DPH": "VAT",
    "Bez DPH": "Net",
    "Sadzba DPH": "VAT rate",
    "Základ dane": "Taxable amount",
    "Spolu bez DPH": "Total excl. VAT",
    "Spolu s DPH": "Total incl. VAT",
    "Odpočet zálohy": "Less advance payment",
    "Na úhradu": "Amount due",
    "Vystavil": "Issued by",
    "QR kód PAY by square s platobnými údajmi": "PAY by square QR code with payment details",
    "Európsky QR kód (EPC) s platobnými údajmi": "European QR code (EPC) with payment details",
    "Faktúra vo formáte UBL 2.1 (EN 16931 / Peppol BIS Billing 3.0)":
        "Invoice in the UBL 2.1 format (EN 16931 / Peppol BIS Billing 3.0)",
}
_EN_UNITS = {"ks": "pcs", "hod": "hrs", "deň": "days", "mes": "months", "rok": "years", "bal": "pkg",
             "súb": "set", "paušál": "flat rate"}


@dataclass(frozen=True)
class Language:
    """Slovak; the other languages override what differs."""
    code: str
    label: str
    texts: dict[str, str] = field(default_factory=dict)
    units: dict[str, str] = field(default_factory=dict)

    def text(self, slovak: str) -> str:
        return slovak

    def unit(self, unit: str) -> str:
        """Only for display: the unit code in the XML is derived from the Slovak name."""
        return self.units.get(unit, unit)

    def money(self, value: Decimal, currency: str = "EUR") -> str:
        return fmt_money(value, currency)

    def unit_price(self, value: Decimal, currency: str = "EUR") -> str:
        return fmt_unit_price(value, currency)

    def num(self, value: Decimal) -> str:
        return fmt_num(value)

    def date(self, value: str | date) -> str:
        return _as_date(value).strftime("%d.%m.%Y")

    def vat_text(self, inv) -> str:
        """The statement of the invoice, followed by its translation unless it already contains it."""
        return vat.in_language(inv.vat_regime, inv.vat_text, self.code)


class _Translated(Language):
    def text(self, slovak: str) -> str:
        return self.texts[slovak]

    def money(self, value: Decimal, currency: str = "EUR") -> str:
        return self._amount(money(value), currency)

    def unit_price(self, value: Decimal, currency: str = "EUR") -> str:
        return self._amount(Decimal(fmt_price(value).replace(",", ".")), currency)

    def _amount(self, value: Decimal, currency: str) -> str:
        raise NotImplementedError


class _German(_Translated):
    def _amount(self, value: Decimal, currency: str) -> str:
        number = f"{value:,f}".translate({ord(","): ".", ord("."): ","})
        return f"{number}\u00a0{'€' if currency == 'EUR' else currency}"


class _English(_Translated):
    def _amount(self, value: Decimal, currency: str) -> str:
        sign = "-" if value < 0 else ""
        return f"{sign}{'€' if currency == 'EUR' else currency + '\u00a0'}{abs(value):,f}"

    def num(self, value: Decimal) -> str:
        return fmt_num(value).replace(",", ".")

    def date(self, value: str | date) -> str:
        """The month in words: 03/04/2026 would be ambiguous. Not strftime, which follows the system locale."""
        d = _as_date(value)
        month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[d.month - 1]
        return f"{d.day}\u00a0{month}\u00a0{d.year}"


def _as_date(value: str | date) -> date:
    return value if isinstance(value, date) else date.fromisoformat(value)


LANGUAGES: dict[str, Language] = {language.code: language for language in (
    Language("sk", "Slovenčina"),
    _German("de", "Nemčina", _DE, _DE_UNITS),
    _English("en", "Angličtina", _EN, _EN_UNITS),
)}


def check(code: str) -> str:
    if code not in LANGUAGES:
        raise ValueError("Vyber jazyk PDF zo zoznamu.")
    return code
