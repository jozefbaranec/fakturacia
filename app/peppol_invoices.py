"""Sending issued invoices through the digital postman, one by one and only when the user asks for it.

The exact XML is stored before it leaves. From then on the invoice is locked, because nobody can say
after an interrupted connection whether the postman took it. Another attempt sends the same XML with
the same key, so the postman does not send it twice."""

from __future__ import annotations

import re
import threading
from datetime import date, datetime
from hashlib import sha256

from . import db, invoices, peppol, ubl, validate
from .invoices import InvoiceView, PeppolDocument
from .peppol import Connection, Postman
from .sapi import PeppolError

MANDATORY_SINCE = date(2027, 1, 1)  # e-invoices between domestic companies
NOT_CHOSEN = ("missing", "unverified", "rejected")

_lock = threading.Lock()


class NotRegistered(PeppolError):
    """The buyer cannot receive through Peppol; the user may decide to send the invoice anyway."""


def problem(inv: InvoiceView, connection: Connection | None) -> str:
    """Why the invoice cannot be sent, as far as it is known without asking anybody."""
    if not connection:
        return "Poštár nie je pripojený. Pripoj ho v Nastaveniach."
    if connection.state in NOT_CHOSEN:
        return "Firma ešte nemá u poštára povolené odosielanie. Over jej stav v Nastaveniach."
    sender, receiver = ubl.participants(inv)
    if sender != connection.participant:
        return "DIČ dodávateľa na faktúre nie je to, s ktorým je pripojený poštár."
    if not receiver:
        return "Odberateľovi chýba DIČ (slovenská firma) alebo IČ DPH (zahraničná firma)."
    if receiver.startswith(ubl.SK_DIC_SCHEME) and not re.fullmatch(r"\d{4}:\d{10}", receiver, re.ASCII):
        return "DIČ odberateľa musí mať 10 číslic."
    if inv.totals.gross < 0:
        return "Dobropis cez Peppol aplikácia zatiaľ neposiela. Vystav ho v portáli poštára."
    return ""


def is_mandatory(inv: InvoiceView) -> bool:
    """A domestic invoice of a VAT payer to a company, issued since 2027."""
    receiver = ubl.participants(inv)[1]
    return (inv.issue >= MANDATORY_SINCE and bool(inv.supplier.get("company_ic_dph"))
            and receiver.startswith(ubl.SK_DIC_SCHEME))


def send(slug: str, invoice_id: int, *, unregistered: bool = False) -> PeppolDocument:
    """unregistered: also to a buyer who is not in the network. The postman keeps such an invoice."""
    with _lock:
        inv, connection = _load(invoice_id), peppol.connection(slug)
        if inv.locked:
            raise PeppolError("Faktúra už cez Peppol išla.")
        if found := problem(inv, connection):
            raise PeppolError(found)
        xml = ubl.build(inv)
        _check(xml)
        postman, access, receiver = peppol.connectors()[connection.connector], connection.access, ubl.participants(inv)[1]
        postman.login(access)
        if errors := postman.check(access, xml)[0]:
            raise PeppolError("Poštár by faktúru odmietol: " + " ".join(errors[:3]))
        if not unregistered and not postman.is_registered(access, receiver):
            raise NotRegistered(f"Odberateľ s adresou {receiver} nie je v sieti Peppol. Faktúra neodišla.")
        with db.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            current = invoices._load(c, invoice_id)
            if current is None or current.locked or ubl.build(current) != xml:
                raise PeppolError("Faktúra sa medzitým zmenila. Skontroluj ju a skús to znova.")
            c.execute("INSERT OR REPLACE INTO peppol_documents (invoice_id, connector, test, sender, receiver, xml, state) "
                      "VALUES (?, ?, ?, ?, ?, ?, 'sending')",
                      (invoice_id, connection.connector, int(postman.test), connection.participant, receiver, xml))
        return _transmit(postman, connection, invoice_id, first=True)


def resume(slug: str, invoice_id: int) -> PeppolDocument:
    """Another attempt with an invoice whose sending was interrupted or failed."""
    with _lock:
        document = _load(invoice_id).peppol
        if not document or document.state not in ("sending", "failed"):
            raise PeppolError("Túto faktúru netreba posielať znova.")
        connection = _connection(slug, document)
        return _transmit(peppol.connectors()[connection.connector], connection, invoice_id, first=False)


def refresh(slug: str, invoice_id: int) -> PeppolDocument:
    with _lock:
        document = _load(invoice_id).peppol
        if not document or not document.provider_id:
            raise PeppolError("Poštár túto faktúru ešte nepotvrdil.")
        connection = _connection(slug, document)
        return _update(peppol.connectors()[connection.connector], connection, invoice_id, document.provider_id)


def _load(invoice_id: int) -> InvoiceView:
    inv = invoices.load(invoice_id)
    if not inv:
        raise PeppolError("Faktúra neexistuje.")
    return inv


def _connection(slug: str, document: PeppolDocument) -> Connection:
    found = peppol.connection(slug)
    if not found or (found.connector, found.participant) != (document.connector, document.sender):
        raise PeppolError("Faktúra išla cez iné pripojenie, než je teraz v Nastaveniach. Pripoj pôvodného poštára.")
    return found


def _check(xml: bytes) -> None:
    try:
        result = validate.validate(xml)
    except Exception as exc:
        raise PeppolError(f"Validáciu XML sa nepodarilo spustiť, faktúra neodišla: {exc}") from exc
    if not result.complete:
        raise PeppolError("Bez pravidiel Peppol sa faktúra neposiela. Spusti „uv run python scripts/update_rules.py "
                          "--peppol“ a reštartuj aplikáciu.")
    if not result.ok:
        raise PeppolError("XML faktúry nie je platné, preto neodišla. Chyby sú na detaile faktúry.")


def _key(number: str) -> str:
    """Made of the number, so that it is the same even after the company is restored from a backup."""
    return "fakturacia-" + sha256(number.encode()).hexdigest()


def _transmit(postman: Postman, connection: Connection, invoice_id: int, *, first: bool) -> PeppolDocument:
    inv = _load(invoice_id)
    document = inv.peppol
    try:
        sent = postman.send(connection.access, document.xml, document_id=inv.number, receiver=document.receiver,
                            idempotency_key=_key(inv.number))
    except PeppolError as exc:
        # refused for sure; a repeated attempt may be refused only now, although the first one passed
        if 400 <= exc.status < 500 if first else exc.status in (400, 409, 422):
            _release(invoice_id)
            raise
        _store(invoice_id, state="sending", detail=str(exc))
        raise PeppolError(f"{exc} Nie je isté, či poštár faktúru prevzal. Na jej detaile klikni na Skúsiť znova, "
                          "dvakrát neodíde.", exc.code, True, exc.status) from exc
    state = "rejected" if not sent.accepted else "undeliverable" if sent.undeliverable else "pending"
    _store(invoice_id, state=state, reason="", detail=sent.detail, provider_id=sent.id,
           sent_at=_now() if sent.accepted else "", checked_at=_now())
    try:
        return _update(postman, connection, invoice_id, sent.id)
    except _Refused:
        raise
    except PeppolError:  # it is sent, only the details are missing
        return _load(invoice_id).peppol


class _Refused(PeppolError):
    pass


def _update(postman: Postman, connection: Connection, invoice_id: int, provider_id: str) -> PeppolDocument:
    found = postman.delivery(connection.access, provider_id)
    if found.refused:
        _release(invoice_id)
        raise _Refused(f"Poštár faktúru pri kontrole odmietol a do siete neodišla. Oprav ju a pošli znova. {found.detail}".strip())
    _store(invoice_id, state=found.state, reason=found.reason, detail=found.detail, fs_state=found.fs_state,
           delivered_at=_local(found.delivered_at), checked_at=_now(),
           **({"sent_at": _local(found.sent_at)} if found.sent_at else {}))
    return _load(invoice_id).peppol


def _store(invoice_id: int, **values: str) -> None:
    with db.tx() as c:
        c.execute(f"UPDATE peppol_documents SET {', '.join(f'{k} = ?' for k in values)} WHERE invoice_id = ?",
                  [*values.values(), invoice_id])


def _release(invoice_id: int) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM peppol_documents WHERE invoice_id = ?", (invoice_id,))


def _now() -> str:
    return datetime.now().isoformat(timespec="minutes")


def _local(instant: str) -> str:
    """2026-12-27T10:00:00.123456789Z in the time of this computer."""
    try:
        return datetime.fromisoformat(instant).astimezone().replace(tzinfo=None).isoformat(timespec="minutes")
    except ValueError:
        return ""
