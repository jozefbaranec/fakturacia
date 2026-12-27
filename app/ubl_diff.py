"""What differs between two versions of a received document, for the user to decide which one to keep."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import astuple, dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
from itertools import zip_longest

from .calc import fmt_money, fmt_num, fmt_unit_price
from .ubl_reader import Document, File, Item, Party

PARTY = {"name": "názov", "street": "ulica", "city": "mesto", "zip": "PSČ", "country": "krajina", "ico": "IČO", "dic": "DIČ",
         "ic_dph": "IČ DPH", "email": "e-mail", "phone": "telefón", "endpoint": "adresa v Peppole"}


@dataclass(frozen=True)
class Change:
    label: str
    old: str
    new: str


def changes(old: Document, new: Document) -> list[Change]:
    """Empty when both say the same, even if the files are written differently."""
    out = []
    for (label, before, old_text), (new_label, after, new_text) in _pairs(old, new):
        if before != after:
            out.append(Change(label or new_label, old_text, f"{new_text} (iný obsah)" if old_text == new_text else new_text))
    return out


Value = tuple[str, object, str]  # label, what is compared, what is shown


def _pairs(old: Document, new: Document) -> Iterator[tuple[Value, Value]]:
    yield from zip(_header(old), _header(new))
    for name, describe in (("accounts", _account), ("items", _item), ("adjustments", _adjustment),
                           ("vat_groups", _vat_group), ("files", _file)):
        for n, (a, b) in enumerate(zip_longest(getattr(old, name), getattr(new, name)), 1):
            yield (_value(describe, a, n, old.currency), _value(describe, b, n, new.currency))


def _value(describe, entry, n: int, currency: str) -> Value:
    if entry is None:
        return "", None, ""
    label, compared, text = describe(entry, currency)
    return f"{label} {n}", compared, text


def _header(d: Document) -> list[Value]:
    def day(text: str) -> str:
        return date.fromisoformat(text).strftime("%d.%m.%Y") if text else ""

    def amount(value: Decimal | None) -> str:
        return "" if value is None else fmt_money(value, d.currency)

    def party(title: str, p: Party) -> list[Value]:
        return [(f"{title}, {label}", getattr(p, key), getattr(p, key)) for key, label in PARTY.items()]
    plain = [("Druh dokladu", d.title), ("Číslo", d.number), ("Dátum vystavenia", day(d.issue_date)),
             ("Dátum dodania", day(d.delivery_date)), ("Splatnosť", day(d.due_date)), ("Mena", d.currency),
             ("Poznámka", d.note), ("Objednávka", d.order_reference), ("Referencia", d.buyer_reference),
             ("K faktúre", ", ".join(d.corrects))]
    # no amount and zero say the same
    amounts = [("Spolu bez DPH", d.net), ("DPH", d.vat), ("Spolu s DPH", d.gross), ("Už uhradené", d.prepaid),
               ("Zaokrúhlenie", d.rounding), ("Na úhradu", d.payable)]
    return ([(label, text, text) for label, text in plain] + [(label, v or Decimal(0), amount(v)) for label, v in amounts]
            + party("Dodávateľ", d.supplier) + party("Odberateľ", d.buyer))


def _joined(*texts: str) -> str:
    return " · ".join(t for t in texts if t)


def _account(a, currency: str) -> Value:
    return "Účet", astuple(a), _joined(a.iban, a.bic, a.name, a.reference and f"symbol {a.reference}")


def _item(i: Item, currency: str) -> Value:
    price = "" if i.price is None else fmt_unit_price(i.price, currency) + (
        f" / {fmt_num(i.price_quantity)}" if i.price_quantity else "")
    return "Položka", astuple(i), _joined(
        i.name, i.description, "" if i.quantity is None else f"{fmt_num(i.quantity)} {i.unit}".strip(), price,
        "" if i.vat_rate is None else f"DPH {fmt_num(i.vat_rate)} %", "" if i.net is None else fmt_money(i.net, currency))


def _adjustment(a, currency: str) -> Value:
    return "Zľava alebo prirážka", astuple(a), _joined(a.reason, fmt_money(a.amount, currency))


def _vat_group(g, currency: str) -> Value:
    return "Rozpis DPH", astuple(g), _joined(
        "bez sadzby" if g.rate is None else f"{fmt_num(g.rate)} %", "" if g.base is None else f"základ {fmt_money(g.base, currency)}",
        "" if g.vat is None else f"DPH {fmt_money(g.vat, currency)}", g.reason)


def _file(f: File, currency: str) -> Value:
    return "Príloha", (f.name, f.description, f.url, sha256(f.data).digest()), _joined(f.url or f.name, f.description)
