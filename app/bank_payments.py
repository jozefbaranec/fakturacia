"""Incoming bank payments stored in the company database and their assignment to invoices.

Nothing is recorded as paid until the user confirms it. One bank payment can cover
several invoices; what is left stays open until it is assigned or put aside."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import uuid4

from . import db, invoices
from .banks import Movement
from .calc import dec, money, parse_amount
from .invoices import InvoiceView, Payment

FILE = "file"  # connector of payments from an uploaded statement, see app/statement.py
STATES = {"open": "Na priradenie", "done": "Priradené", "ignored": "Odložené", "": "Všetky"}


class DuplicatePayment(ValueError):
    """The invoice already has a payment entered by hand that looks like this one."""

    def __init__(self, invoice_id: int):
        super().__init__("Na faktúre už je ručne zadaná úhrada, ktorá vyzerá ako táto platba. "
                         "Prepoj ju, alebo potvrď, že ide o ďalšiu úhradu.")
        self.invoice_id = invoice_id


@dataclass
class Assigned:
    payment_id: int
    invoice_id: int
    number: str
    amount: Decimal


@dataclass
class BankPayment:
    id: int
    connector: str
    account: str
    booked_on: str
    amount: Decimal
    currency: str
    counterparty_name: str
    counterparty_iban: str
    variable_symbol: str
    message: str
    ignored: bool
    assigned: list[Assigned] = field(default_factory=list)

    @property
    def remaining(self) -> Decimal:
        return max(self.amount - sum((a.amount for a in self.assigned), Decimal(0)), Decimal("0.00"))

    @property
    def state(self) -> str:
        return "done" if not self.remaining else "ignored" if self.ignored else "open"


def store(connector: str, account: str, movements: list[Movement]) -> int:
    """Save incoming payments not stored yet; returns their count."""
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        new = _new(c, connector, account, movements)
        for m in new:
            c.execute(
                "INSERT INTO bank_transactions (connector, account, bank_id, booked_on, amount, currency, "
                "counterparty_name, counterparty_iban, variable_symbol, message) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (connector, account, uuid4().hex if connector == FILE else m.bank_id, m.booked_on.isoformat(),
                 str(money(m.amount)), m.currency, m.counterparty_name, m.counterparty_iban, m.variable_symbol,
                 m.message))
    return len(new)


def count_new(connector: str, account: str, movements: list[Movement]) -> int:
    """How many payments store() would add."""
    with db.tx() as c:
        return len(_new(c, connector, account, movements))


def _new(c, connector: str, account: str, movements: list[Movement]) -> list[Movement]:
    """Incoming payments not stored yet. A bank connection knows its own ones by their identifier.
    A statement file has no reliable one, and the same payment has another one in each of them, so
    payments of a file are compared by content. Every stored one stands for a single payment, so
    two equal payments of a day stay two; that works because both sources cover whole days."""
    incoming = [m for m in movements if money(m.amount) > 0]
    if not incoming:
        return []
    days = [m.booked_on.isoformat() for m in incoming]
    rows = c.execute("SELECT * FROM bank_transactions WHERE account = ? AND booked_on BETWEEN ? AND ? ORDER BY id",
                     (account, min(days), max(days))).fetchall()
    if connector != FILE:
        known = {r["bank_id"] for r in c.execute(
            "SELECT bank_id FROM bank_transactions WHERE connector = ? AND account = ?", (connector, account))}
        unknown = []
        for m in incoming:
            if m.bank_id not in known:
                known.add(m.bank_id)
                unknown.append(m)
        incoming, rows = unknown, [r for r in rows if r["connector"] == FILE]
    stored = defaultdict(list)
    for r in rows:
        stored[r["booked_on"], dec(r["amount"]), r["currency"], r["variable_symbol"].lstrip("0")].append(
            _account_number(r["counterparty_iban"]))

    def unmatched(rest: list[Movement], same) -> list[Movement]:
        left = []
        for m in rest:
            payers = stored[m.booked_on.isoformat(), money(m.amount), m.currency, m.variable_symbol.lstrip("0")]
            payer = _account_number(m.counterparty_iban)
            found = next((i for i, other in enumerate(payers) if same(payer, other)), None)
            if found is None:
                left.append(m)
            else:
                del payers[found]
        return left

    # first by the same payer, then the ones whose payer one of the sources does not tell
    return unmatched(unmatched(incoming, lambda a, b: a == b), lambda a, b: not a or not b)


def _account_number(text: str) -> str:
    """One form of a Slovak or Czech IBAN and the domestic number Fio banka gives, e.g. 19-2000145399/0800."""
    text = text.replace(" ", "").upper()
    if iban := re.fullmatch(r"(?:SK|CZ)\d\d(\d{4})(\d{6})(\d{10})", text):
        return "/".join((iban[1], iban[2], iban[3]))
    if domestic := re.fullmatch(r"(?:(\d{1,6})-)?(\d{1,10})/(\d{4})", text):
        return "/".join((domestic[3], (domestic[1] or "").zfill(6), domestic[2].zfill(10)))
    return text


def _load(c, transaction_id: int | None = None) -> list[BankPayment]:
    where, args = ("WHERE id = ?", (transaction_id,)) if transaction_id is not None else ("", ())
    found = {r["id"]: BankPayment(
        r["id"], r["connector"], r["account"], r["booked_on"], dec(r["amount"]), r["currency"],
        r["counterparty_name"], r["counterparty_iban"], r["variable_symbol"], r["message"], bool(r["ignored"]),
    ) for r in c.execute(f"SELECT * FROM bank_transactions {where} ORDER BY booked_on DESC, id DESC", args)}
    for r in c.execute("SELECT p.id, p.invoice_id, p.amount, p.bank_transaction_id, i.number "
                       "FROM invoice_payments p JOIN invoices i ON i.id = p.invoice_id "
                       "WHERE p.bank_transaction_id IS NOT NULL ORDER BY p.id"):
        if r["bank_transaction_id"] in found:
            found[r["bank_transaction_id"]].assigned.append(
                Assigned(r["id"], r["invoice_id"], r["number"], dec(r["amount"])))
    return list(found.values())


def list_all() -> list[BankPayment]:
    with db.tx() as c:
        c.execute("BEGIN")
        return _load(c)


def get(transaction_id: int) -> BankPayment | None:
    with db.tx() as c:
        c.execute("BEGIN")
        return next(iter(_load(c, transaction_id)), None)


# ---------- suggestions ----------

@dataclass
class Suggestion:
    invoice: InvoiceView
    reason: str  # "vs" | "message" | "amount" | "chosen"
    amount: Decimal  # what would be recorded on the invoice
    manual: Payment | None  # entered by hand, probably this very payment

    @property
    def certain(self) -> bool:
        """Safe to offer for confirmation without showing the other invoices."""
        return self.reason in ("vs", "message") and self.amount > 0 and not self.manual


def _symbol(text: str) -> str:
    return text.strip().lstrip("0") if text.strip().isdigit() else ""


def _manual_payment(payment: BankPayment, inv: InvoiceView) -> Payment | None:
    """A payment of the same amount, or one that settled the invoice before the bank payment was loaded."""
    unlinked = [p for p in inv.payments if p.bank_transaction_id is None and p.amount <= payment.remaining]
    same = [p for p in unlinked if p.amount == payment.remaining]
    return next(iter(same or (unlinked if inv.is_paid else [])), None)


def _suggestion(payment: BankPayment, inv: InvoiceView, reason: str) -> Suggestion:
    return Suggestion(inv, reason, min(payment.remaining, inv.outstanding), _manual_payment(payment, inv))


def _fits(payment: BankPayment, inv: InvoiceView) -> bool:
    return (inv.payable > 0 and inv.currency == payment.currency
            and all(a.invoice_id != inv.id for a in payment.assigned))


def suggest(payment: BankPayment, all_invoices: list[InvoiceView]) -> list[Suggestion]:
    """Invoices the payment may belong to: by the variable symbol, then a symbol written
    in the message, and only then by an equal balance."""
    if payment.state != "open":
        return []
    fitting = [inv for inv in all_invoices if _fits(payment, inv)]
    symbol = _symbol(payment.variable_symbol)
    # A short number is a symbol only when marked, as in the message of the European QR code.
    marked = r"(?<![A-Z0-9])VS[:.\s]*(\d{1,10})(?!\d)"
    in_message = {_symbol(n) for n in re.findall(r"\d{4,}", payment.message)
                  + re.findall(marked, payment.message, re.I)} if not symbol else set()
    for reason, symbols in (("vs", {symbol}), ("message", in_message)):
        # A settled invoice is offered only to link its payment entered by hand.
        found = [s for inv in fitting if (vs := _symbol(inv.variable_symbol)) and vs in symbols
                 and ((s := _suggestion(payment, inv, reason)).amount or s.manual)]
        if found:
            return found
    return [_suggestion(payment, inv, "amount") for inv in fitting if inv.outstanding == payment.remaining]


def choices(payment: BankPayment, all_invoices: list[InvoiceView]) -> list[InvoiceView]:
    """Every unpaid invoice the payment can be assigned to."""
    return [inv for inv in all_invoices if _fits(payment, inv) and not inv.is_paid]


def chosen(payment: BankPayment, inv: InvoiceView) -> Suggestion | None:
    return _suggestion(payment, inv, "chosen") if payment.state == "open" and _fits(payment, inv) else None


# ---------- assignment ----------

def _open_pair(c, transaction_id: int, invoice_id: int) -> tuple[BankPayment, InvoiceView]:
    payment = next(iter(_load(c, transaction_id)), None)
    inv = invoices._load(c, invoice_id)
    if payment is None or inv is None:
        raise LookupError("Platba alebo faktúra neexistuje")
    if not payment.remaining:
        raise ValueError("Platba je už celá priradená.")
    if any(a.invoice_id == inv.id for a in payment.assigned):
        raise ValueError(f"Platba je už priradená k faktúre {inv.number}.")
    if inv.currency != payment.currency:
        raise ValueError("Mena platby a faktúry sa nezhoduje.")
    if inv.payable <= 0:
        raise ValueError("K tejto faktúre sa prijatá platba nedá priradiť.")
    return payment, inv


def assign(transaction_id: int, invoice_id: int, amount: str, *, duplicate_ok: bool = False) -> None:
    """Record the payment, or its part, on the invoice."""
    paid = parse_amount(amount, "Suma")
    if not paid:
        raise ValueError("Suma musí byť väčšia ako nula.")
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        payment, inv = _open_pair(c, transaction_id, invoice_id)
        if not duplicate_ok and _manual_payment(payment, inv):
            raise DuplicatePayment(invoice_id)
        if paid > payment.remaining:
            raise ValueError("Suma presahuje nepriradenú časť platby.")
        if paid > inv.outstanding:
            raise ValueError(f"Suma presahuje zostatok faktúry {inv.number}. Preplatok nechaj na platbe.")
        c.execute("INSERT INTO invoice_payments (invoice_id, amount, payment_date, bank_transaction_id, from_bank) "
                  "VALUES (?, ?, ?, ?, 1)", (invoice_id, str(paid), payment.booked_on, transaction_id))
        c.execute("UPDATE bank_transactions SET ignored = 0 WHERE id = ?", (transaction_id,))


def link(transaction_id: int, invoice_id: int, payment_id: int) -> None:
    """Connect a payment entered by hand with the bank payment instead of recording it twice."""
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        payment, inv = _open_pair(c, transaction_id, invoice_id)
        manual = next((p for p in inv.payments if p.id == payment_id and p.bank_transaction_id is None), None)
        if manual is None:
            raise LookupError("Ručne zadaná úhrada neexistuje")
        if manual.amount > payment.remaining:
            raise ValueError("Ručne zadaná úhrada je vyššia ako nepriradená časť platby.")
        c.execute("UPDATE invoice_payments SET bank_transaction_id = ? WHERE id = ?", (transaction_id, payment_id))
        c.execute("UPDATE bank_transactions SET ignored = 0 WHERE id = ?", (transaction_id,))


def unassign(transaction_id: int, payment_id: int) -> None:
    payment = get(transaction_id)
    found = next((a for a in payment.assigned if a.payment_id == payment_id), None) if payment else None
    if not found:
        raise LookupError("Priradenie neexistuje")
    invoices.delete_payment(found.invoice_id, payment_id)


def set_ignored(transaction_id: int, ignored: bool) -> None:
    with db.tx() as c:
        if not c.execute("UPDATE bank_transactions SET ignored = ? WHERE id = ?",
                         (int(ignored), transaction_id)).rowcount:
            raise LookupError("Platba neexistuje")
