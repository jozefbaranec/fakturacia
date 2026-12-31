"""Invoice persistence, numbering and the view-model used by PDF/XML/UI."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, DecimalException

from . import db, languages, payment_qr, vat
from .calc import Line, Totals, compute, dec, lines_from_rows, money, parse_amount, parse_item_number

PARTNER_FIELDS = [
    "name", "street", "city", "zip", "country", "ico", "dic", "ic_dph",
    "email", "email_cc", "buyer_reference", "due_days", "note", "qr_code",
]


# ---------- numbering ----------

class NumberFormatError(ValueError):
    pass


class DueDaysError(ValueError):
    pass


class PartnerDueDaysError(DueDaysError):
    def __init__(self, partner_id: int):
        super().__init__("Pred vystavením faktúry oprav splatnosť partnera (celé číslo od 0 do 999).")
        self.partner_id = partner_id


def parse_due_days(value: str) -> int | None:
    """Days until the due date; None when the field is empty."""
    text = value.strip()
    if not text:
        return None
    if not re.fullmatch(r"[0-9]{1,3}", text):
        raise DueDaysError("Splatnosť: zadaj celé číslo od 0 do 999.")
    return int(text)


def default_due_days(settings: dict) -> int:
    days = parse_due_days(settings.get("default_due_days", ""))
    return 14 if days is None else days


def partner_due_days(partner, default: int | None) -> int | None:
    """Due days of a partner row, or the default. Rows saved by older versions may be out of range."""
    if partner["due_days"] is None:
        return default
    try:
        return parse_due_days(str(partner["due_days"]))
    except DueDaysError as e:
        raise PartnerDueDaysError(partner["id"]) from e


def _number_format_parts(fmt: str, today: date) -> tuple[str, str, int]:
    """Resolve date tokens and return the text before and after the counter, plus its width."""
    date_tokens = {
        "{RRRR}": str(today.year),
        "{RR}": f"{today.year % 100:02d}",
        "{MM}": f"{today.month:02d}",
    }
    parts = []
    counter_index = None
    width = 4
    for part in re.split(r"(\{[^{}]*\})", fmt):
        if part in date_tokens:
            parts.append(date_tokens[part])
        elif m := re.fullmatch(r"\{C(?::(\d+))?\}", part):
            if counter_index is not None:
                raise NumberFormatError("Formát čísla musí obsahovať presne jeden čítač {C} alebo {C:n}.")
            counter_index = len(parts)
            try:
                width = int(m.group(1) or 4)
                if not 1 <= width <= 32:
                    raise ValueError
            except ValueError as e:
                raise NumberFormatError("Šírka čítača musí byť v rozsahu 1 až 32.") from e
        elif "{" in part or "}" in part:
            raise NumberFormatError("Nepodporovaný alebo neúplný token vo formáte čísla.")
        else:
            parts.append(part)
    if counter_index is None:
        raise NumberFormatError("Formát čísla musí obsahovať presne jeden čítač {C} alebo {C:n}.")
    return "".join(parts[:counter_index]), "".join(parts[counter_index:]), width


def validate_number_format(fmt: str) -> None:
    _number_format_parts(fmt, date.today())


def next_number(fmt: str, today: date | None = None) -> str:
    today = today or date.today()
    before, after, width = _number_format_parts(fmt, today)
    pattern = re.compile(rf"{re.escape(before)}(\d+){re.escape(after)}")

    # The year can be displayed with two or four digits within the same series.
    # Keep every other part of the format, including literal prefixes and the month.
    alternate_format = re.sub(r"\{RR(?:RR)?\}", lambda m: "{RR}" if m[0] == "{RRRR}" else "{RRRR}", fmt)
    alternate_pattern = None
    if alternate_format != fmt:
        alternate_before, alternate_after, _ = _number_format_parts(alternate_format, today)
        alternate_pattern = re.compile(rf"{re.escape(alternate_before)}(\d+){re.escape(alternate_after)}")

    issue_year = f"{today.year:04d}-"
    max_counter = 0
    with db.tx() as c:
        for row in c.execute("SELECT number, issue_date FROM invoices "
                             "UNION ALL SELECT number, issue_date FROM deleted_invoice_numbers"):
            match = pattern.fullmatch(row["number"])
            if match is None and alternate_pattern and row["issue_date"].startswith(issue_year):
                match = alternate_pattern.fullmatch(row["number"])
            if match:
                max_counter = max(max_counter, int(match[1]))
    return before + str(max_counter + 1).zfill(width) + after


# ---------- view model ----------

@dataclass
class Payment:
    id: int
    payment_date: str
    amount: Decimal
    bank_transaction_id: int | None = None


@dataclass
class PeppolDocument:
    """The invoice as it was handed over to the digital postman."""
    connector: str
    test: bool
    sender: str
    receiver: str
    xml: bytes
    state: str
    reason: str
    detail: str
    provider_id: str
    fs_state: str
    sent_at: str
    delivered_at: str
    checked_at: str


SENT_LOCK = "Faktúra už išla cez Peppol, preto sa nedá upraviť ani zmazať."


@dataclass
class InvoiceView:
    row: dict
    supplier: dict
    buyer: dict
    items: list[dict]
    totals: Totals
    payments: list[Payment]
    peppol: PeppolDocument | None = None

    @property
    def locked(self) -> bool:
        """Left to the real network, or may have left."""
        return self.peppol is not None and not self.peppol.test

    def in_language(self, code: str) -> InvoiceView:
        """The same invoice with another language of the PDF; nothing is stored."""
        return replace(self, row=self.row | {"pdf_language": languages.check(code)})

    def __getattr__(self, name):
        try:
            return self.row[name]
        except KeyError as e:
            raise AttributeError(name) from e

    @property
    def issue(self) -> date:
        return date.fromisoformat(self.row["issue_date"])

    @property
    def due(self) -> date:
        return date.fromisoformat(self.row["due_date"])

    @property
    def delivery(self) -> date:
        return date.fromisoformat(self.row["delivery_date"])

    @property
    def advance_amount(self) -> Decimal:
        return dec(self.row["advance_amount"])

    @property
    def without_vat(self) -> bool:
        """Supply to another EU member state: the invoice shows no VAT, only the tax base."""
        return self.row["vat_regime"] != vat.DOMESTIC

    @property
    def regime_missing(self) -> bool:
        """Domestic invoice without VAT for a VAT payer in the EU, e.g. an imported one."""
        return (not self.without_vat and not any(ln.vat_rate for ln in self.totals.lines)
                and vat.suggest(self.supplier.get("company_ic_dph"),
                                {"country": "", "ic_dph": ""} | self.buyer) != vat.DOMESTIC)

    @property
    def payable(self) -> Decimal:
        return self.totals.gross - self.advance_amount

    @property
    def paid_amount(self) -> Decimal:
        return sum((p.amount for p in self.payments), Decimal("0.00"))

    # Payments are stored as positive amounts settled in the document's direction:
    # received for an invoice, refunded to the buyer for a credit note (negative payable).

    @property
    def outstanding(self) -> Decimal:
        """Unsettled amount, always non-negative."""
        return max(abs(self.payable) - self.paid_amount, Decimal("0.00"))

    @property
    def balance(self) -> Decimal:
        """Unsettled amount with the document's sign (negative for a credit note)."""
        return -self.outstanding if self.payable < 0 else self.outstanding

    @property
    def paid_date(self) -> str | None:
        paid = Decimal("0.00")
        for payment in self.payments:
            paid += payment.amount
            if paid >= abs(self.payable):
                return payment.payment_date
        return None

    @property
    def is_paid(self) -> bool:
        return self.outstanding == 0

    @property
    def is_partially_paid(self) -> bool:
        return self.paid_amount > 0 and self.outstanding > 0

    @property
    def is_overdue(self) -> bool:
        return not self.is_paid and self.due < date.today()


def _load(c, invoice_id: int) -> InvoiceView | None:
    row = c.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if not row:
        return None
    items = [dict(i) for i in c.execute(
        "SELECT * FROM invoice_items WHERE invoice_id = ? ORDER BY position", (invoice_id,)
    )]
    payments = [
        Payment(p["id"], p["payment_date"], dec(p["amount"]), p["bank_transaction_id"])
        for p in c.execute(
            "SELECT id, payment_date, amount, bank_transaction_id FROM invoice_payments WHERE invoice_id = ? "
            "ORDER BY payment_date, id", (invoice_id,)
        )
    ]
    sent = c.execute("SELECT * FROM peppol_documents WHERE invoice_id = ?", (invoice_id,)).fetchone()
    return InvoiceView(
        row=dict(row),
        supplier=json.loads(row["supplier_json"]),
        buyer=json.loads(row["buyer_json"]),
        items=items,
        totals=compute(lines_from_rows(items)),
        payments=payments,
        peppol=PeppolDocument(**{k: sent[k] for k in sent.keys() if k != "invoice_id"}) if sent else None,
    )


def _check_unlocked(c, invoice_id: int) -> None:
    if c.execute("SELECT 1 FROM peppol_documents WHERE invoice_id = ? AND test = 0", (invoice_id,)).fetchone():
        raise ValueError(SENT_LOCK)


def load(invoice_id: int) -> InvoiceView | None:
    with db.tx() as c:
        c.execute("BEGIN")
        return _load(c, invoice_id)


def list_all(status: str = "", q: str = "") -> list[InvoiceView]:
    with db.tx() as c:
        c.execute("BEGIN")
        out = [_load(c, r["id"]) for r in c.execute(
            "SELECT id FROM invoices ORDER BY issue_date DESC, number DESC"
        )]
    return filter_list(out, status, q)


def filter_list(out: list[InvoiceView], status: str, q: str = "") -> list[InvoiceView]:
    if status == "unpaid":
        out = [v for v in out if not v.is_paid]
    elif status == "overdue":
        out = [v for v in out if v.is_overdue]
    elif status == "paid":
        out = [v for v in out if v.is_paid]
    if q:
        ql = q.lower()
        out = [v for v in out if ql in v.number.lower() or ql in v.buyer.get("name", "").lower()]
    return out


# ---------- save ----------

def partner_snapshot(partner_id: int) -> dict:
    with db.tx() as c:
        p = c.execute("SELECT * FROM partners WHERE id = ?", (partner_id,)).fetchone()
    if not p:
        raise ValueError("Partner neexistuje")
    return {k: p[k] for k in PARTNER_FIELDS}


def _iso_date(value: str, label: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError) as e:
        raise ValueError(f"Zadaj platný dátum {label}.") from e


def save(invoice_id: int | None, header: dict, lines: list[Line], refresh_snapshots: bool) -> int:
    """Insert or update an invoice. Snapshots of supplier/buyer are refreshed on
    create, and on edit only when refresh_snapshots is True (so old invoices keep
    the addresses they were issued with)."""
    if not lines:
        raise ValueError("Faktúra musí mať aspoň jednu položku")
    lines = [
        Line(
            description=line.description,
            quantity=parse_item_number(line.quantity, "Množstvo"),
            unit=line.unit,
            unit_price=parse_item_number(line.unit_price, "Cena"),
            vat_rate=parse_item_number(line.vat_rate, "DPH"),
        )
        for line in lines
    ]
    try:
        gross = money(compute(lines).gross)
    except DecimalException as e:
        raise ValueError("Suma faktúry je mimo podporovaného rozsahu.") from e
    settings = db.get_settings()
    fields = {
        k: header[k]
        for k in [
            "number", "partner_id",
            "variable_symbol", "constant_symbol", "buyer_reference", "order_reference",
            "currency", "note", "footer_note",
        ]
    }
    for key, label in (("issue_date", "vystavenia"), ("delivery_date", "dodania"),
                       ("due_date", "splatnosti")):
        fields[key] = _iso_date(header.get(key, ""), label)
    if refresh_snapshots or invoice_id is None:
        fields["buyer_json"] = db.dumps(partner_snapshot(int(header["partner_id"])))
        fields["supplier_json"] = db.dumps(db.supplier_snapshot(settings))

    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        if invoice_id is None:
            previous_advance = "0.00"
            previous_vat = (vat.DOMESTIC, "")
            previous_language = languages.DEFAULT
            previous_qr = payment_qr.BY_SQUARE
            supplier_json, buyer_json = fields["supplier_json"], fields["buyer_json"]
        else:
            previous = c.execute(
                "SELECT advance_amount, currency, vat_regime, vat_text, supplier_json, buyer_json, "
                "pdf_language, qr_code "
                "FROM invoices WHERE id = ?", (invoice_id,)
            ).fetchone()
            if previous is None:
                raise ValueError("Faktúra neexistuje")
            _check_unlocked(c, invoice_id)
            previous_advance = previous["advance_amount"]
            previous_vat = (previous["vat_regime"], previous["vat_text"])
            previous_qr = previous["qr_code"]
            previous_language = previous["pdf_language"]
            supplier_json = fields.get("supplier_json", previous["supplier_json"])
            buyer_json = fields.get("buyer_json", previous["buyer_json"])
            if fields["currency"] != previous["currency"] and c.execute(
                "SELECT 1 FROM invoice_payments WHERE invoice_id = ?", (invoice_id,)
            ).fetchone():
                raise ValueError("Mena faktúry s evidovanými úhradami sa nedá zmeniť.")
        advance = parse_amount(header.get("advance_amount", previous_advance), "Odpočet zálohy")
        if advance > 0 and advance > gross:
            raise ValueError("Odpočet zálohy nesmie presiahnuť sumu faktúry s DPH.")
        fields["advance_amount"] = str(advance)
        fields["qr_code"] = payment_qr.check(header.get("qr_code", previous_qr), fields["currency"])
        fields["vat_regime"] = header.get("vat_regime", previous_vat[0])
        try:
            fields["vat_text"] = vat.check(
                fields["vat_regime"], header.get("vat_text", previous_vat[1]),
                json.loads(supplier_json), json.loads(buyer_json), [ln.vat_rate for ln in lines])
        except vat.PartyError as e:
            if "buyer_json" in fields:
                raise
            raise ValueError(f"{e} Potom tu zaškrtni aktualizáciu údajov dodávateľa a odberateľa.") from e
        fields["pdf_language"] = languages.check(header.get("pdf_language", previous_language))
        dup = c.execute(
            "SELECT id FROM invoices WHERE number = ? AND id IS NOT ?", (fields["number"], invoice_id)
        ).fetchone()
        if dup:
            raise ValueError(f"Faktúra s číslom {fields['number']} už existuje")
        if invoice_id is None:
            cols = ", ".join(fields)
            qs = ", ".join("?" for _ in fields)
            invoice_id = c.execute(
                f"INSERT INTO invoices ({cols}) VALUES ({qs})", list(fields.values())
            ).lastrowid
        else:
            sets = ", ".join(f"{k} = ?" for k in fields)
            c.execute(
                f"UPDATE invoices SET {sets}, updated_at = datetime('now') WHERE id = ?",
                [*fields.values(), invoice_id],
            )
            c.execute("DELETE FROM invoice_items WHERE invoice_id = ?", (invoice_id,))
        for pos, ln in enumerate(lines, 1):
            c.execute(
                "INSERT INTO invoice_items (invoice_id, position, description, quantity, unit, "
                "unit_price, vat_rate) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (invoice_id, pos, ln.description, str(ln.quantity), ln.unit,
                 str(ln.unit_price), str(ln.vat_rate)),
            )
    return invoice_id


def set_language(invoice_id: int, code: str) -> None:
    """Also for an invoice locked by Peppol: its XML does not depend on the language of the PDF."""
    with db.tx() as c:
        c.execute("UPDATE invoices SET pdf_language = ? WHERE id = ?", (languages.check(code), invoice_id))


def record_delivery(invoice_id: int, accepted: list[str], *, reached: bool, append: bool) -> None:
    """Remember who got the invoice. It counts as sent only when a main recipient was
    accepted (reached); otherwise a record of an earlier successful delivery is kept."""
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT sent_at, sent_to FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        if row is None or (row["sent_at"] and not reached):
            return
        previous = [a for a in (row["sent_to"] or "").split(", ") if a] if append else []
        sent_at = datetime.now().isoformat(timespec="minutes") if reached else None
        c.execute("UPDATE invoices SET sent_at = ?, sent_to = ? WHERE id = ?",
                  (sent_at, ", ".join(dict.fromkeys(previous + accepted)), invoice_id))


def delete(invoice_id: int) -> None:
    """Delete an invoice and remember its number, which next_number() then skips."""
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        _check_unlocked(c, invoice_id)
        c.execute("INSERT OR REPLACE INTO deleted_invoice_numbers (number, issue_date) "
                  "SELECT number, issue_date FROM invoices WHERE id = ?", (invoice_id,))
        c.execute("DELETE FROM invoices WHERE id = ?", (invoice_id,))


def _insert_payment(c, invoice_id: int, amount: Decimal, payment_date: str) -> None:
    c.execute(
        "INSERT INTO invoice_payments (invoice_id, amount, payment_date) VALUES (?, ?, ?)",
        (invoice_id, str(amount), payment_date),
    )


def save_payment(invoice_id: int, amount: str, payment_date: str, payment_id: int | None = None,
                 *, submission: str | None = None) -> None:
    paid = parse_amount(amount, "Úhrada")
    if not paid:
        raise ValueError("Suma úhrady musí byť väčšia ako nula.")
    paid_on = _iso_date(payment_date, "úhrady")
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM invoices WHERE id = ?", (invoice_id,)).fetchone():
            raise LookupError("Faktúra neexistuje")
        if payment_id is None:
            db.claim_payment(c, submission)
            _insert_payment(c, invoice_id, paid, paid_on)
        elif c.execute(
            "SELECT 1 FROM invoice_payments WHERE invoice_id = ? AND id = ? AND bank_transaction_id IS NOT NULL",
            (invoice_id, payment_id),
        ).fetchone():
            raise ValueError("Úhrada je prepojená s bankovým pohybom. Najprv zruš priradenie.")
        elif not c.execute(
            "UPDATE invoice_payments SET amount = ?, payment_date = ? WHERE invoice_id = ? AND id = ?",
            (str(paid), paid_on, invoice_id, payment_id),
        ).rowcount:
            raise LookupError("Úhrada neexistuje")


def delete_payment(invoice_id: int, payment_id: int) -> None:
    """Delete a payment. One entered by hand and linked to a bank payment later is only unlinked."""
    with db.tx() as c:
        if c.execute(
            "UPDATE invoice_payments SET bank_transaction_id = NULL "
            "WHERE invoice_id = ? AND id = ? AND bank_transaction_id IS NOT NULL AND from_bank = 0",
            (invoice_id, payment_id),
        ).rowcount:
            return
        if not c.execute(
            "DELETE FROM invoice_payments WHERE invoice_id = ? AND id = ?", (invoice_id, payment_id)
        ).rowcount:
            raise LookupError("Úhrada neexistuje")


def settle(invoice_id: int, payment_date: str) -> bool:
    paid_on = _iso_date(payment_date, "úhrady")
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        inv = _load(c, invoice_id)
        if inv is None:
            raise LookupError("Faktúra neexistuje")
        if inv.outstanding == 0:
            return False
        _insert_payment(c, invoice_id, inv.outstanding, paid_on)
        return True


def defaults_for_new(settings: dict, partner_id: int | None = None) -> dict:
    today = date.today()
    due_days = default_due_days(settings)
    buyer_reference = ""
    regime = vat.DOMESTIC
    language = languages.DEFAULT
    qr_code = payment_qr.BY_SQUARE
    if partner_id:
        with db.tx() as c:
            p = c.execute("SELECT id, due_days, buyer_reference, country, ic_dph, pdf_language, qr_code "
                          "FROM partners WHERE id = ?",
                          (partner_id,)).fetchone()
        if p:
            due_days = partner_due_days(p, due_days)
            buyer_reference = p["buyer_reference"]
            regime = vat.suggest(settings["company_ic_dph"], p)
            qr_code = payment_qr.suggest(p)
            language = p["pdf_language"]
    number = next_number(settings["number_format"], today)
    return {
        "number": number,
        "partner_id": partner_id,
        "issue_date": today.isoformat(),
        "delivery_date": today.isoformat(),
        "due_date": (today + timedelta(days=due_days)).isoformat(),
        "variable_symbol": re.sub(r"\D", "", number)[-10:],
        "constant_symbol": "",
        "buyer_reference": buyer_reference,
        "order_reference": "",
        "currency": "EUR",
        "advance_amount": "",
        "vat_regime": regime,
        "vat_text": "",
        "qr_code": qr_code,
        "pdf_language": language,
        "note": settings.get("default_note", ""),
        "footer_note": settings.get("default_footer", ""),
    }
