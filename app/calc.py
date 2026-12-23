"""Invoice arithmetic. All money in Decimal, rounded half-up to cents.

Rules follow EN 16931 so the PDF and the UBL XML always agree:
- line net        = round(quantity * unit_price, 2)
- VAT per rate    = round(sum(line nets at that rate) * rate / 100, 2)
- total incl. VAT = sum(nets) + sum(VAT per rate)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
ITEM_NUMBER_LIMIT = Decimal("1000000000")
ITEM_NUMBER_SCALE = Decimal("0.000000001")

# Unit label shown on the invoice -> UN/ECE Recommendation 20 code used in UBL.
UNITS: dict[str, str] = {
    "ks": "H87",
    "hod": "HUR",
    "deň": "DAY",
    "mes": "MON",
    "rok": "ANN",
    "km": "KMT",
    "kg": "KGM",
    "m": "MTR",
    "m²": "MTK",
    "l": "LTR",
    "bal": "XPK",
    "súb": "SET",
    "paušál": "C62",
}

VAT_RATES = ["23", "19", "5", "0"]


def dec(value, default: str = "0") -> Decimal:
    text = "" if value is None else str(value).strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        number = Decimal(text or default)
    except InvalidOperation as e:
        raise ValueError(f"Neplatné číslo: {value!r}") from e
    if not number.is_finite():
        raise ValueError(f"Neplatné číslo: {value!r}")
    return number


def parse_item_number(value, label: str, default: str = "0") -> Decimal:
    try:
        number = dec(value, default)
    except ValueError as e:
        raise ValueError(f"{label}: zadaj platné číslo.") from e
    if number.copy_abs() >= ITEM_NUMBER_LIMIT or number != number.quantize(ITEM_NUMBER_SCALE):
        raise ValueError(f"{label}: zadaj najviac 9 číslic pred a 9 číslic za desatinnou čiarkou.")
    return number.normalize()


def money(d: Decimal) -> Decimal:
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


def parse_amount(value: str, label: str) -> Decimal:
    try:
        amount = dec(value)
        if amount.is_finite() and amount >= 0 and money(amount) == amount:
            return money(amount)
    except (ValueError, InvalidOperation):
        pass
    raise ValueError(f"{label}: zadaj nezápornú sumu s najviac dvoma desatinnými miestami.")


@dataclass
class Line:
    description: str
    quantity: Decimal
    unit: str
    unit_price: Decimal
    vat_rate: Decimal

    @property
    def net(self) -> Decimal:
        return money(self.quantity * self.unit_price)

    @property
    def unit_code(self) -> str:
        return UNITS.get(self.unit, "C62")


@dataclass
class VatGroup:
    rate: Decimal
    base: Decimal
    vat: Decimal


@dataclass
class Totals:
    lines: list[Line]
    groups: list[VatGroup] = field(default_factory=list)
    net: Decimal = Decimal("0.00")
    vat: Decimal = Decimal("0.00")
    gross: Decimal = Decimal("0.00")


def compute(lines: list[Line]) -> Totals:
    bases: dict[Decimal, Decimal] = {}
    for ln in lines:
        bases[ln.vat_rate] = bases.get(ln.vat_rate, Decimal("0")) + ln.net
    groups = [
        VatGroup(rate=r, base=money(b), vat=money(b * r / 100))
        for r, b in sorted(bases.items(), key=lambda kv: -kv[0])
    ]
    net = money(sum((g.base for g in groups), Decimal("0")))
    vat = money(sum((g.vat for g in groups), Decimal("0")))
    return Totals(lines=lines, groups=groups, net=net, vat=vat, gross=net + vat)


def lines_from_rows(rows) -> list[Line]:
    return [
        Line(
            description=r["description"],
            quantity=dec(r["quantity"]),
            unit=r["unit"],
            unit_price=dec(r["unit_price"]),
            vat_rate=dec(r["vat_rate"]),
        )
        for r in rows
    ]


def fmt_money(d: Decimal, currency: str = "EUR") -> str:
    """Slovak formatting: 1 234,56 €"""
    return _with_currency(f"{money(d):.2f}".replace(".", ","), currency)


def fmt_unit_price(d: Decimal, currency: str = "EUR") -> str:
    """Unit price on the invoice, never rounded: 0,333 € or 1 234,50 €"""
    return _with_currency(fmt_price(d), currency)


def _with_currency(number: str, currency: str) -> str:
    sign = "-" if number.startswith("-") else ""
    whole, frac = number.lstrip("-").split(",")
    groups = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    sym = "€" if currency == "EUR" else currency
    return f"{sign}{'\u00a0'.join(groups)},{frac}\u00a0{sym}"


def fmt_num(d: Decimal) -> str:
    """Quantity / rate without trailing zeros, decimal comma."""
    s = format(d.normalize(), "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s.replace(".", ",")


def fmt_price(d: Decimal) -> str:
    """Unit price for input fields: at least 2 decimals, more only when needed (0,125)."""
    s = fmt_num(d)
    whole, _, frac = s.partition(",")
    return f"{whole},{frac.ljust(2, '0')}"
