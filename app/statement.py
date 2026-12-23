"""Bank statement uploaded as a file: XML camt.053 (ISO 20022), no connection to the bank needed.

Slovak banks follow the SBA standard based on camt.053.001.02
(https://www.sbaonline.sk/wp-content/uploads/2021/07/xml-statement-sk-2_6.docx). Newer versions of the
message only wrap some values in one more element. The upload waits in memory until the user confirms
what will be stored."""

from __future__ import annotations

import re
import secrets
import threading
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal, InvalidOperation

from lxml import etree

from . import bank_payments, banks, db
from .banks import Movement

MAX_BYTES = 10 * 1024 * 1024
MAX_AMOUNT = Decimal(10) ** 15
NAMESPACE = "urn:iso:std:iso:20022:tech:xsd:camt.053.001."
UNSUPPORTED = ("Tento súbor nie je výpis vo formáte XML camt.053. V internet bankingu hľadaj formát "
               "„XML“, „SEPA XML“ alebo „camt.053“.")


class StatementError(ValueError):
    pass


@dataclass
class AccountStatement:
    """Everything the file says about one account, even when it is split into more statements."""
    account: str  # IBAN, or another number when the bank gives none
    movements: list[Movement] = field(default_factory=list)
    since: str = ""  # ISO dates, empty when the file has neither a period nor movements
    until: str = ""

    @property
    def incoming(self) -> int:
        return sum(m.amount > 0 for m in self.movements)


# ---------- reading the file ----------

def parse(data: bytes) -> list[AccountStatement]:
    if not data.strip():
        raise StatementError("Vyber súbor s výpisom.")
    if len(data) > MAX_BYTES:
        raise StatementError(f"Súbor je väčší ako {MAX_BYTES // 1024 // 1024} MB. Stiahni výpis za kratšie obdobie.")
    if data.startswith(b"PK"):
        raise StatementError("Súbor je archív. Rozbaľ ho a nahraj z neho súbor XML.")
    if data.startswith(b"%PDF"):
        raise StatementError("Výpis v PDF aplikácia nečíta. V banke ho stiahni vo formáte XML camt.053.")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
                             remove_comments=True, remove_pis=True)
    try:
        root = etree.fromstring(data, parser)
    except (etree.XMLSyntaxError, ValueError) as exc:
        if data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<?xml"):
            raise StatementError("Súbor XML je poškodený alebo neúplný. Stiahni výpis znova.") from exc
        raise StatementError(UNSUPPORTED) from exc
    if root.getroottree().docinfo.internalDTD is not None:  # a statement has none, entities may hide in it
        raise StatementError("Súbor XML obsahuje definíciu DOCTYPE, ktorá do výpisu nepatrí.")
    if not (etree.QName(root).namespace or "").startswith(NAMESPACE):
        raise StatementError(UNSUPPORTED)
    found: dict[str, AccountStatement] = {}
    try:
        for statement in _all(root, "BkToCstmrStmt/Stmt"):
            _read_statement(statement, found)
    except (ValueError, InvalidOperation) as exc:
        if isinstance(exc, StatementError):
            raise
        raise StatementError("Výpis obsahuje neplatný dátum alebo sumu.") from exc
    if not found:
        raise StatementError("V súbore nie je žiadny výpis z účtu.")
    return list(found.values())


def _all(element, path: str) -> list:
    """Descendants by their path; the namespace differs between versions of the message."""
    return element.findall("/".join(f"{{*}}{name}" for name in path.split("/")))


def _text(element, *paths: str) -> str:
    """Text of the first filled element of the given paths."""
    for path in paths:
        for found in _all(element, path):
            if text := " ".join((found.text or "").split()):
                return text
    return ""


def _day(element, *paths: str) -> str:
    text = _text(element, *paths)
    return date.fromisoformat(text[:10]).isoformat() if text else ""


def _amount(element, path: str) -> tuple[Decimal, str]:
    found = _all(element, path)
    if not found:
        raise StatementError("Pri niektorom pohybe vo výpise chýba suma.")
    amount, currency = Decimal((found[0].text or "").strip()), found[0].get("Ccy", "")
    if not amount.is_finite() or not 0 <= amount < MAX_AMOUNT or not re.fullmatch("[A-Z]{3}", currency):
        raise StatementError("Výpis obsahuje neplatnú sumu alebo menu.")
    return amount, currency


def _read_statement(statement, found: dict[str, AccountStatement]) -> None:
    account = _text(statement, "Acct/Id/IBAN", "Acct/Id/Othr/Id").replace(" ", "").upper()
    if not account:
        raise StatementError("Vo výpise chýba číslo účtu.")
    movements = [m for entry in _all(statement, "Ntry") for m in _entry(entry)]
    days = [m.booked_on.isoformat() for m in movements]
    since = _day(statement, "FrToDt/FrDtTm") or min(days, default="")
    until = _day(statement, "FrToDt/ToDtTm") or max(days, default="")
    whole = found.setdefault(account, AccountStatement(account))
    whole.movements += movements
    whole.since = min(filter(None, (whole.since, since)), default="")
    whole.until = max(whole.until, until)


def _entry(entry) -> list[Movement]:
    """Movements of one booked entry; a bulk payment is split when its items add up to the entry."""
    if _text(entry, "Sts/Cd", "Sts") not in ("BOOK", ""):
        return []
    direction = _text(entry, "CdtDbtInd")
    if direction not in ("CRDT", "DBIT"):
        raise StatementError("Pri niektorom pohybe vo výpise chýba, či ide o príjem alebo výdaj.")
    day = _day(entry, "BookgDt/Dt", "BookgDt/DtTm", "ValDt/Dt", "ValDt/DtTm")
    if not day:
        raise StatementError("Pri niektorom pohybe vo výpise chýba dátum.")
    amount, currency = _amount(entry, "Amt")
    sign = 1 if direction == "CRDT" else -1
    note = _text(entry, "AddtlNtryInf")
    if note.startswith("<"):  # Tatra banka puts its own escaped XML here, with nothing for the user
        note = ""
    whole = Movement("", date.fromisoformat(day), sign * amount, currency, message=note)
    details = _all(entry, "NtryDtls/TxDtls")
    if not details:
        return [whole]
    if len(details) == 1:
        return [_with_details(whole, details[0], sign)]
    items = []
    for item in details:
        path = next((p for p in ("Amt", "AmtDtls/TxAmt/Amt") if _all(item, p)), None)
        if not path or _text(item, "CdtDbtInd") not in (direction, ""):
            break
        part, part_currency = _amount(item, path)
        if part_currency != currency:
            break
        items.append(_with_details(replace(whole, amount=sign * part), item, sign))
    if len(items) == len(details) and sum(m.amount for m in items) == whole.amount:
        return items
    return [replace(whole, message=whole.message or f"Hromadná platba, počet položiek: {len(details)}")]


def _with_details(movement: Movement, item, sign: int) -> Movement:
    party, agent = ("Dbtr", "DbtrAgt") if sign > 0 else ("Cdtr", "CdtrAgt")
    account = _text(item, f"RltdPties/{party}Acct/Id/IBAN").replace(" ", "").upper()
    if not account and (account := _text(item, f"RltdPties/{party}Acct/Id/Othr/Id")):
        code = _text(item, f"RltdAgts/{agent}/FinInstnId/ClrSysMmbId/MmbId", f"RltdAgts/{agent}/FinInstnId/Othr/Id")
        if "/" not in account and re.fullmatch(r"\d{4}", code):
            account = f"{account}/{code}"
    message = " ".join(" ".join(e.text.split()) for e in _all(item, "RmtInf/Ustrd") if e.text)
    references = [_text(item, "Refs/EndToEndId"),
                  *(e.text or "" for e in _all(item, "RmtInf/Strd/CdtrRefInf/Ref")), message]
    return replace(
        movement,
        counterparty_name=_text(item, f"RltdPties/{party}/Nm", f"RltdPties/{party}/Pty/Nm",
                                f"RltdPties/{party}Acct/Nm", f"RltdPties/Ultmt{party}/Nm",
                                f"RltdPties/Ultmt{party}/Pty/Nm"),
        counterparty_iban=account,
        variable_symbol=next(filter(None, map(_symbol, references)), ""),
        message=message or _text(item, "RmtInf/Strd/AddtlRmtInf", "AddtlTxInf") or movement.message,
    )


def _symbol(text: str) -> str:
    """/VS123/SS/KS of the SBA standard; Czech banks and people also write VS:123 or VS 123."""
    found = re.search(r"(?<![A-Z0-9])VS[:.\s]*(\d{1,10})(?!\d)", text, re.I)
    return found[1] if found else ""


# ---------- upload waiting for a confirmation ----------

@dataclass
class AccountPreview:
    statement: AccountStatement
    new: int
    own: bool


_waiting: dict[str, tuple[str, list[AccountStatement]]] = {}  # company → its last upload
_lock = threading.Lock()


def upload(slug: str, data: bytes) -> str:
    """Token of the parsed file, which replaces the previous one of the company."""
    statements, token = parse(data), secrets.token_urlsafe(16)
    with _lock:
        _waiting[slug] = token, statements
    return token


def _get(slug: str, token: str) -> list[AccountStatement]:
    found = _waiting.get(slug)
    if not found or found[0] != token:
        raise StatementError("Tento výpis už nie je pripravený na uloženie. Nahraj ho znova.")
    return found[1]


def preview(slug: str, token: str) -> list[AccountPreview]:
    own = {db.get_settings()["iban"].replace(" ", "").upper()}
    own |= {a.iban for c in banks.connections(slug).values() for a in c.accounts}
    return [AccountPreview(s, bank_payments.count_new(bank_payments.FILE, s.account, s.movements), s.account in own)
            for s in _get(slug, token)]


def save(slug: str, token: str) -> int:
    """Store the new incoming payments; returns their count."""
    added = sum(bank_payments.store(bank_payments.FILE, s.account, s.movements) for s in _get(slug, token))
    with _lock:
        if slug in _waiting and _waiting[slug][0] == token:
            del _waiting[slug]
    return added
