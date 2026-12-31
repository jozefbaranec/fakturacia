"""Invoices and credit notes received through the digital postman or uploaded as XML files.

A document is acknowledged only after it was stored, so nothing gets lost when the connection or
the application stops in between. The original XML is kept unchanged and documents from the postman
cannot be deleted; one that cannot be read is kept as well. An uploaded file has to be readable and
can be deleted, because the user has the original."""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
from functools import cached_property

from . import db, locks, peppol, profiles, ubl_diff, ubl_reader
from .calc import dec, money, parse_amount
from .invoices import Payment, _iso_date
from .peppol import Connection, Postman
from .peppol_invoices import NOT_CHOSEN, _local, _now
from .sapi import WIPED, Downloaded, PeppolError, Received

log = logging.getLogger(__name__)

FILE = "file"  # connector of uploaded documents
MAX_BYTES = 50_000_000  # of one uploaded file
EVERY = 3600  # seconds between downloads while the application runs
SUMMARY = ("id, connector, test, receiver, provider_id, sender, received_at, kind, number, supplier_name, buyer_json, issue_date, "
           "due_date, currency, total, payable, available_until, acknowledged, seen, stored_at")


@dataclass
class ReceivedDocument:
    """Amounts are negative for a credit note. Payments are positive in the direction of the document:
    paid for an invoice, returned by the supplier for a credit note."""
    row: dict
    payments: list[Payment] = field(default_factory=list)
    same: list[int] = field(default_factory=list)  # other documents with the same supplier and number

    def __getattr__(self, name):
        try:
            return self.__dict__["row"][name]
        except KeyError as e:
            raise AttributeError(name) from e

    @property
    def uploaded(self) -> bool:
        return self.row["connector"] == FILE

    @property
    def readable(self) -> bool:
        return self.row["kind"] in ("invoice", "credit")

    @property
    def missing(self) -> bool:
        """Only a record that it came: the postman wiped the content before it was downloaded."""
        return self.row["kind"] == "missing"

    @property
    def deletable(self) -> bool:
        return self.uploaded or self.missing

    def check(self, settings: dict[str, str]) -> BuyerCheck:
        return check_buyer(json.loads(self.row["buyer_json"]), settings) if self.readable else BuyerCheck(False, [])

    @property
    def total(self) -> Decimal:
        return dec(self.row["total"])

    @property
    def payable(self) -> Decimal:
        return dec(self.row["payable"])

    @property
    def paid_amount(self) -> Decimal:
        return sum((p.amount for p in self.payments), Decimal("0.00"))

    @property
    def outstanding(self) -> Decimal:
        return max(abs(money(self.payable)) - self.paid_amount, Decimal("0.00"))

    @property
    def balance(self) -> Decimal:
        return -self.outstanding if self.payable < 0 else self.outstanding

    @property
    def paid_date(self) -> str | None:
        paid = Decimal("0.00")
        for payment in self.payments:
            paid += payment.amount
            if paid >= abs(money(self.payable)):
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
        return bool(self.readable and not self.is_paid and self.due_date and self.due_date < date.today().isoformat())

    @cached_property
    def _read(self) -> tuple[ubl_reader.Document | None, str]:
        try:
            return ubl_reader.read(self.row["xml"]), ""
        except ubl_reader.UnreadableDocument as exc:
            return None, str(exc)

    @property
    def content(self) -> ubl_reader.Document | None:
        """What is in the XML; only for a document from load()."""
        return self._read[0]

    @property
    def problem(self) -> str:
        return self._read[1]

    @property
    def account(self) -> ubl_reader.Account | None:
        """The first one with a valid IBAN."""
        return next((a for a in self.content.accounts if _valid_iban(a.iban)), None) if self.content else None

    @property
    def variable_symbol(self) -> str:
        return _variable_symbol(self.account.reference) if self.account else ""


def _valid_iban(text: str) -> bool:
    iban = re.sub(r"\s", "", text).upper()
    if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", iban):
        return False
    return int("".join(str(int(ch, 36)) for ch in iban[4:] + iban[:4])) % 97 == 1


def _variable_symbol(reference: str) -> str:
    """From "123", "VS123" or "/VS123/SS/KS0308"; empty when the reference is something else."""
    found = re.fullmatch(r"\s*(?:VS:?\s*)?([0-9]{1,10})\s*", reference, re.I) or re.search(r"/VS([0-9]{1,10})(?:/|$)", reference, re.I)
    return found[1] if found else ""


# ---------- stored documents ----------

def _payments(c, document_id: int | None = None) -> dict[int, list[Payment]]:
    out: dict[int, list[Payment]] = {}
    for p in c.execute("SELECT * FROM received_payments WHERE ? IS NULL OR document_id = ? ORDER BY payment_date, id",
                       (document_id, document_id)):
        out.setdefault(p["document_id"], []).append(Payment(p["id"], p["payment_date"], dec(p["amount"])))
    return out


def list_all() -> list[ReceivedDocument]:
    """Without the records of missing documents that were added in another way."""
    with db.tx() as c:
        c.execute("BEGIN")
        payments = _payments(c)
        found = [ReceivedDocument(dict(r), payments.get(r["id"], [])) for r in c.execute(
            f"SELECT {SUMMARY} FROM received_documents ORDER BY coalesce(nullif(issue_date, ''), received_at) DESC, id DESC")]
    present = {(d.test, d.sender, d.number) for d in found if d.readable}
    return [d for d in found if not d.missing or not d.number or (d.test, d.sender, d.number) not in present]


def wiped_after(connector: str) -> int | None:
    """Days after which the postman wipes received documents, judged by the last one; None when it keeps them
    or it is not known."""
    with db.tx() as c:
        last = c.execute("SELECT received_at, available_until FROM received_documents WHERE connector = ? AND kind != 'missing' "
                         "ORDER BY received_at DESC, id DESC LIMIT 1", (connector,)).fetchone()
    if not last or not last["available_until"]:
        return None
    return max((date.fromisoformat(last["available_until"][:10]) - date.fromisoformat(last["received_at"][:10])).days, 0)


def repeated(documents: list[ReceivedDocument]) -> set[int]:
    """Ids of documents that share the supplier and number with another one, like `same` of a loaded one."""
    seen: dict[tuple, int] = {}
    out = set()
    for d in documents:
        for supplier in filter(None, (("id", d.sender) if d.sender else None, ("name", d.supplier_name))):
            other = seen.setdefault((d.test, d.kind, d.number, supplier), d.id)
            if d.number and other != d.id:
                out |= {other, d.id}
    return out


def filter_list(documents: list[ReceivedDocument], status: str, q: str = "") -> list[ReceivedDocument]:
    if status:
        documents = [d for d in documents if d.readable and {
            "unpaid": not d.is_paid, "overdue": d.is_overdue, "paid": d.is_paid}.get(status, True)]
    q = q.strip().lower()
    return [d for d in documents if q in d.number.lower() or q in d.supplier_name.lower()] if q else documents


def _load(c, document_id: int) -> ReceivedDocument | None:
    row = c.execute("SELECT * FROM received_documents WHERE id = ?", (document_id,)).fetchone()
    if not row:
        return None
    same = [r["id"] for r in c.execute(
        "SELECT id FROM received_documents WHERE id != ? AND test = ? AND ((sender = ? AND sender != '') OR supplier_name = ?) AND kind = ? "
        "AND number = ? AND number != ''",
        (document_id, row["test"], row["sender"], row["supplier_name"], row["kind"], row["number"]))]
    return ReceivedDocument(dict(row), _payments(c, document_id).get(document_id, []), same)


def load(document_id: int) -> ReceivedDocument | None:
    with db.tx() as c:
        c.execute("BEGIN")
        return _load(c, document_id)


def mark_seen(document_id: int) -> None:
    with db.tx() as c:
        c.execute("UPDATE received_documents SET seen = 1 WHERE id = ? AND seen = 0", (document_id,))


def unseen() -> int:
    with db.tx() as c:
        return c.execute("SELECT count(*) FROM received_documents WHERE seen = 0").fetchone()[0]


# ---------- payments ----------

def _payable(c, document_id: int) -> ReceivedDocument:
    found = _load(c, document_id)
    if found is None:
        raise LookupError("Doklad neexistuje")
    if not found.readable:
        raise ValueError("Pri tomto doklade sa úhrady neevidujú.")
    return found


def save_payment(document_id: int, amount: str, payment_date: str, payment_id: int | None = None,
                 *, submission: str | None = None) -> None:
    paid = parse_amount(amount, "Úhrada")
    if not paid:
        raise ValueError("Suma úhrady musí byť väčšia ako nula.")
    paid_on = _iso_date(payment_date, "úhrady")
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        _payable(c, document_id)
        if payment_id is None:
            db.claim_payment(c, submission)
            c.execute("INSERT INTO received_payments (document_id, amount, payment_date) VALUES (?, ?, ?)",
                      (document_id, str(paid), paid_on))
        elif not c.execute("UPDATE received_payments SET amount = ?, payment_date = ? WHERE document_id = ? AND id = ?",
                           (str(paid), paid_on, document_id, payment_id)).rowcount:
            raise LookupError("Úhrada neexistuje")


def delete_payment(document_id: int, payment_id: int) -> None:
    with db.tx() as c:
        if not c.execute("DELETE FROM received_payments WHERE document_id = ? AND id = ?",
                         (document_id, payment_id)).rowcount:
            raise LookupError("Úhrada neexistuje")


def settle(document_id: int, payment_date: str) -> bool:
    paid_on = _iso_date(payment_date, "úhrady")
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        found = _payable(c, document_id)
        if found.is_paid:
            return False
        c.execute("INSERT INTO received_payments (document_id, amount, payment_date) VALUES (?, ?, ?)",
                  (document_id, str(found.outstanding), paid_on))
        return True


# ---------- uploaded files ----------

class ForeignDocument(ValueError):
    """The document is for another company; the user may decide to store it anyway."""


@dataclass(frozen=True)
class Upload:
    """state: added, known – the same document is already here and nothing changed, differs – there is
    one with this number and other data, so the user has to decide."""
    state: str
    id: int  # the stored document
    number: str


@dataclass(frozen=True)
class Conflict:
    existing_id: int
    existing_digest: str  # to notice that it changed while the user was deciding
    xml: bytes


@dataclass
class ConflictPreview:
    existing: ReceivedDocument
    changes: list[ubl_diff.Change]


def upload(xml: bytes, *, foreign: bool = False) -> Upload:
    """foreign: also a document for another company."""
    if len(xml) > MAX_BYTES:
        raise ValueError(f"Súbor je väčší ako {MAX_BYTES // 1_000_000} MB.")
    found = ubl_reader.read(xml)
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        same = _with_number(c, found)
        for d in same:
            if d.content and not ubl_diff.changes(d.content, found):
                return Upload("known", d.id, found.number)
        if not foreign and check_buyer(_buyer(found), _settings(c)).foreign:
            buyer = ", ".join(filter(None, (found.buyer.name, found.buyer.ico and f"IČO {found.buyer.ico}",
                                            found.buyer.ic_dph or found.buyer.dic)))
            raise ForeignDocument(f"Doklad {found.number} je pre inú firmu ({buyer}), preto sa neuložil.")
        if same:  # an uploaded one can be replaced
            return Upload("differs", next((d for d in same if d.uploaded), same[0]).id, found.number)
        return Upload("added", _insert(c, _file_values(xml, found)), found.number)


def _settings(c) -> dict[str, str]:
    return db.DEFAULT_SETTINGS | {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings")}


def _with_number(c, found: ubl_reader.Document) -> list[ReceivedDocument]:
    """Stored documents of the same supplier, kind and number; the test environment does not count."""
    summary = _summary(found, found.supplier.endpoint)
    return [ReceivedDocument(dict(r)) for r in c.execute(
        "SELECT * FROM received_documents WHERE test = 0 AND kind = ? AND number = ? "
        "AND ((sender = ? AND sender != '') OR supplier_name = ?) ORDER BY id DESC",
        (summary["kind"], found.number, found.supplier.endpoint, summary["supplier_name"]))]


def _file_values(xml: bytes, found: ubl_reader.Document) -> dict:
    sender = found.supplier.endpoint
    return {"connector": FILE, "test": 0, "receiver": "", "provider_id": sha256(xml).hexdigest(), "type_id": "",
            "sender": sender, "received_at": _now(), "xml": xml, "acknowledged": 1, "seen": 1, "stored_at": _now()
            } | _summary(found, sender)


_waiting: dict[str, tuple[str, list[Conflict]]] = {}  # by company; until the user decides, only in memory
_waiting_lock = threading.Lock()


def wait(slug: str, files: list[tuple[int, bytes]]) -> str:
    """Keep (id of the stored document, uploaded XML) for a decision. Token of the files, which replace
    the previous ones of the company."""
    token = secrets.token_urlsafe(16)
    conflicts = [Conflict(i, sha256(load(i).xml).hexdigest(), xml) for i, xml in files]
    with _waiting_lock:
        _waiting[slug] = token, conflicts
    return token


def _conflicts(slug: str, token: str) -> list[Conflict]:
    found = _waiting.get(slug)
    if not found or found[0] != token:
        raise ValueError("Tieto súbory už nečakajú na rozhodnutie. Ak treba, nahraj ich znova.")
    return found[1]


def preview(slug: str, token: str) -> list[ConflictPreview | None]:
    """None in place of a document that was deleted or changed in the meantime."""
    out = []
    for conflict in _conflicts(slug, token):
        existing = load(conflict.existing_id)
        current = existing and sha256(existing.xml).hexdigest() == conflict.existing_digest
        out.append(ConflictPreview(existing, ubl_diff.changes(existing.content, ubl_reader.read(conflict.xml)))
                   if current else None)
    return out


def resolve(slug: str, token: str, choices: list[str]) -> dict[str, int]:
    """Counts by the choice: "replace", "add" as another document, anything else skips the file.
    A replaced document keeps its payments. All of them are stored, or none."""
    with _waiting_lock:
        conflicts = _conflicts(slug, token)
        done = {"replace": 0, "add": 0, "skip": 0}
        with db.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            for conflict, choice in zip_longest(conflicts, choices[:len(conflicts)], fillvalue=""):
                if choice not in ("replace", "add"):
                    done["skip"] += 1
                    continue
                values = _file_values(conflict.xml, ubl_reader.read(conflict.xml))
                if c.execute("SELECT 1 FROM received_documents WHERE connector = ? AND provider_id = ?",
                             (FILE, values["provider_id"])).fetchone():
                    done["skip"] += 1
                    continue
                if choice == "add":
                    _insert(c, values)
                else:
                    existing = _load(c, conflict.existing_id)
                    if (not existing or not existing.uploaded
                            or sha256(existing.xml).hexdigest() != conflict.existing_digest):
                        raise ValueError(f"Doklad {values['number']} sa nedá prepísať, medzitým sa zmenil alebo prišiel "
                                         "cez Peppol. Nič sa neuložilo.")
                    c.execute(f"UPDATE received_documents SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ?",
                              [*values.values(), existing.id])
                done[choice] += 1
        del _waiting[slug]
        return done


def delete(document_id: int) -> None:
    """Only an uploaded document, together with its payments, or a record of a missing one."""
    with db.tx() as c:
        if not c.execute("DELETE FROM received_documents WHERE id = ? AND (connector = ? OR kind = 'missing')",
                         (document_id, FILE)).rowcount:
            raise ValueError("Zmazať sa dá iba doklad nahratý zo súboru.")


@dataclass(frozen=True)
class BuyerCheck:
    foreign: bool  # no identifier is the one of this company
    problems: list[str]


def _buyer(document: ubl_reader.Document) -> dict:
    return {key: getattr(document.buyer, key) for key in ("ico", "dic", "ic_dph", "name", "zip")} | {
        "from_vat_payer": bool(document.supplier.ic_dph)}


def check_buyer(buyer: dict, settings: dict[str, str]) -> BuyerCheck:
    """Compare the buyer of a document, see _buyer(), with the company in the settings."""
    def plain(text: str) -> str:
        text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
        return re.sub(r"[^0-9A-Z]", "", text.upper())
    problems, matches = [], []
    for key, label in (("ico", "IČO"), ("dic", "DIČ"), ("ic_dph", "IČ DPH"), ("name", "Názov"), ("zip", "PSČ")):
        found, own = buyer[key], settings[f"company_{key}"].strip()
        same = plain(found) == plain(own)
        if key in ("ico", "dic", "ic_dph") and plain(found) and plain(own):
            matches.append(same)
        if same:
            continue
        if not plain(own):
            problems.append(f"{label}: na doklade je {found}, v Nastaveniach firmy chýba.")
        elif plain(found):
            problems.append(f"{label}: na doklade je {found}, tvoja firma má {own}.")
        # DIČ is a part of IČ DPH; a supplier who is not a VAT payer must not state IČ DPH of the buyer
        elif not (key == "dic" and buyer["ic_dph"] or key == "ic_dph" and not buyer["from_vat_payer"]):
            problems.append(f"{label}: na doklade chýba, tvoja firma má {own}.")
    return BuyerCheck(bool(matches) and not any(matches), problems)


# ---------- download from the postman ----------

@dataclass(frozen=True)
class Download:
    added: int
    failed: int = 0
    wiped: int = 0  # recorded without the content, the postman no longer has it
    error: str = ""  # the first one
    retry: bool = False  # an outage, the rest may succeed later


@dataclass(frozen=True)
class AllDownloads:
    """Of all companies."""
    new: int
    failed: bool
    retry: bool


@dataclass(frozen=True)
class LastDownload:
    at: str
    error: str = ""


_lock = threading.Lock()
WAIT = 120  # seconds for another process
LONG = timedelta(days=1)


def _state_path() -> Path:
    return db.DATA_DIR / "prijate.json"


def _state() -> dict[str, dict]:
    """Last download of every company; not in its database, which would then need a new backup every hour."""
    try:
        found = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _save_state(state: dict[str, dict]) -> None:
    draft = _state_path().with_suffix(".tmp")
    draft.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    draft.replace(_state_path())


def _finished(slug: str, error: str = "") -> None:
    state = _state()
    previous = state.get(slug, {})
    state[slug] = {"at": _now(), "error": error}
    if error:
        state[slug] |= {"failing_since": previous.get("failing_since") or _now(), "announced": previous.get("announced", False)}
    _save_state(state)


def last(slug: str) -> LastDownload | None:
    found = _state().get(slug)
    return LastDownload(found["at"], found["error"]) if found else None


def failing_long() -> bool:
    """Whether a connected company has not been downloaded for a day; only once for every such period."""
    with locks.held(db.DATA_DIR / locks.DOWNLOAD, WAIT) as free:
        state = _state()
        found = [s for slug, s in state.items() if s.get("error") and not s.get("announced") and _receives(slug)
                 and datetime.now() - datetime.fromisoformat(s["failing_since"]) >= LONG]
        if not free or not found:
            return False
        for s in found:
            s["announced"] = True
        _save_state(state)
        return True


def download(slug: str, *, everything: bool = False) -> Download:
    """Store new documents of the current company. everything: also those acknowledged earlier,
    e.g. after the company was restored from an older backup."""
    with _lock, locks.held(db.DATA_DIR / locks.DOWNLOAD, WAIT) as free:
        if not free:
            raise PeppolError("Doklady práve načítava kontrola na pozadí. Skús to o chvíľu.", retryable=True)
        try:
            done = _download(slug, everything)
        except PeppolError as exc:
            _finished(slug, str(exc))
            raise
        except Exception:
            _finished(slug, "Neočakávaná chyba aplikácie.")
            raise
        _finished(slug, done.error)
        return done


def _download(slug: str, everything: bool) -> Download:
    connection = peppol.connection(slug)
    if not connection:
        raise PeppolError("Poštár nie je pripojený. Pripoj ho v Nastaveniach.")
    if connection.participant != peppol.participant(db.get_settings()):
        raise PeppolError("DIČ firmy sa od pripojenia zmenilo. Pripoj poštára znova.")
    postman = peppol.connectors()[connection.connector]
    added = failed = wiped = 0
    error = ""
    for item in postman.received(connection.access, everything=everything):
        try:
            taken = _take(postman, connection, item, everything)
            added += taken == "added"
            wiped += taken == "wiped"
        except PeppolError as exc:  # the others may be fine, this one is offered again next time
            failed += 1
            error = error or str(exc)
            if exc.retryable:  # an outage or too many requests
                return Download(added, failed, wiped, error, retry=True)
    return Download(added, failed, wiped, error)


def _take(postman: Postman, connection: Connection, item: Received, everything: bool) -> str:
    """added, wiped (only a record of it), or empty when it was here before."""
    key = (connection.connector, connection.participant, item.id)
    with db.tx() as c:
        stored = c.execute("SELECT acknowledged FROM received_documents WHERE connector = ? AND receiver = ? "
                           "AND provider_id = ?", key).fetchone()
    taken = ""
    if not stored:
        try:
            found = postman.download(connection.access, item.id)
            taken = "added"
        except PeppolError as exc:
            if exc.code != WIPED:
                raise
            found, taken = Downloaded(b""), "wiped"
        _store(postman, connection, item, found)
    if not stored or not stored["acknowledged"] or not everything:
        postman.acknowledge(connection.access, item.id)
        with db.tx() as c:
            c.execute("UPDATE received_documents SET acknowledged = 1 WHERE connector = ? AND receiver = ? "
                      "AND provider_id = ?", key)
    return taken


def _store(postman: Postman, connection: Connection, item: Received, document: Downloaded) -> None:
    values = {"connector": connection.connector, "test": int(postman.test), "receiver": connection.participant,
              "provider_id": item.id, "type_id": item.type_id, "sender": item.sender,
              "received_at": _local(item.received_at) or _now(), "xml": document.xml,
              "available_until": _local(document.available_until) if document.available_until else "",
              "kind": "other" if document.xml else "missing", "number": item.number,
              "supplier_name": item.sender, "stored_at": _now()}
    try:
        found = ubl_reader.read(document.xml)
    except ubl_reader.UnreadableDocument as exc:
        log.warning("Prijatý doklad sa nedá prečítať: %s", exc)
    else:
        values |= _summary(found, item.sender)
    if not db.current_path().is_file():  # archived while the postman was answering
        raise PeppolError("Firma bola medzitým archivovaná.", retryable=True)
    with db.tx() as c:
        _insert(c, values)


def _summary(found: ubl_reader.Document, sender: str) -> dict:
    sign = -1 if found.credit else 1
    return {"kind": "credit" if found.credit else "invoice", "number": found.number,
            "supplier_name": found.supplier.name or sender, "buyer_json": db.dumps(_buyer(found)), "issue_date": found.issue_date,
            "due_date": found.due_date, "currency": found.currency, "total": str(sign * found.gross),
            "payable": str(sign * found.payable)}


def _insert(c, values: dict) -> int:
    if values["kind"] in ("invoice", "credit") and values["sender"]:  # no longer missing, see list_all()
        c.execute("UPDATE received_documents SET seen = 1 WHERE kind = 'missing' AND test = ? AND sender = ? AND number = ?",
                  (values["test"], values["sender"], values["number"]))
    return c.execute(f"INSERT INTO received_documents ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                     list(values.values())).lastrowid


def _receives(slug: str) -> bool:
    connection = peppol.connection(slug)
    return bool(connection) and connection.state not in (*NOT_CHOSEN, "sending")


def download_all(stop: threading.Event | None = None) -> AllDownloads:
    """New documents of every company that receives through its postman."""
    new, failed, retry = 0, False, False
    for path in profiles.profile_paths():
        if stop and stop.is_set():
            break
        if not _receives(path.stem):
            continue
        try:
            token = db.use(path)
            try:
                done = download(path.stem)
            finally:
                db.release(token)
            new += done.added + done.wiped
            failed, retry = failed or bool(done.failed), retry or done.retry
        except PeppolError as exc:  # shown in the list of documents
            failed, retry = True, retry or exc.retryable
            log.warning("Prijaté faktúry firmy %s sa nepodarilo načítať: %s", path.stem, exc)
        except Exception:
            failed = True
            log.exception("Načítanie prijatých faktúr firmy %s zlyhalo", path.stem)
    return AllDownloads(new, failed, retry)


def run(stop: threading.Event) -> None:
    while not stop.is_set():
        download_all(stop)
        stop.wait(EVERY)
