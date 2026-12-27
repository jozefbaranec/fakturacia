"""Connection of a company to its digital postman.

A company has one. Its access data are kept in data/peppol/<slug>.json, outside its database,
exports and e-mail backups."""

from __future__ import annotations

import json
import re
import threading
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import db
from .sapi import Access, PeppolError, Sapi
from .ubl import SK_DIC_SCHEME


@dataclass(frozen=True)
class Status:
    """state: active – sends and receives, sending – receives through another postman on purpose,
    registering, elsewhere – another postman still holds the registration, rejected – has to be chosen
    again, unverified – not chosen on the portal of the tax office yet, missing – the postman does not
    know the company or the key cannot see it, unknown."""
    state: str
    holder: str = ""  # the other postman, if known


@dataclass(frozen=True)
class Delivery:
    """state: pending, submitted, delivered, undeliverable (the recipient is not in the network yet),
    failed (nothing left, may be sent again), rejected. refused: rejected before it left, so the
    invoice may be corrected and sent under the same number."""
    state: str
    refused: bool = False
    reason: str = ""
    detail: str = ""
    fs_state: str = ""  # report to the tax office: reported, pending, not_required, rejected
    sent_at: str = ""
    delivered_at: str = ""


class Postman(Sapi, ABC):
    guide: str  # template in app/templates/peppol_guides/
    test = False  # nothing leaves to the real network

    @abstractmethod
    def status(self, access: Access) -> Status: ...

    @abstractmethod
    def check(self, access: Access, xml: bytes) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """(errors, warnings) of an invoice; nothing is sent to the network or stored."""

    @abstractmethod
    def is_registered(self, access: Access, participant: str) -> bool:
        """Whether the recipient is in the network."""

    @abstractmethod
    def delivery(self, access: Access, document_id: str) -> Delivery:
        """Current state of a sent document."""


@dataclass(frozen=True)
class Connection:
    connector: str
    client_id: str
    client_secret: str = field(repr=False)
    participant: str
    state: str
    holder: str = ""
    checked_at: str = ""

    @property
    def access(self) -> Access:
        return Access(self.client_id, self.client_secret, self.participant)


def connectors() -> dict[str, Postman]:
    from . import verteco

    return {c.id: c for c in (verteco.PRODUCTION, verteco.TEST)}


def participant(settings: dict[str, str]) -> str:
    """Own Peppol ID, which is made of DIČ."""
    dic = re.sub(r"\s", "", settings["company_dic"])
    if (settings["company_country"].strip() or "SK").upper() != "SK" or not re.fullmatch(r"[0-9]{10}", dic):
        raise PeppolError("Do údajov firmy doplň slovenské DIČ, má 10 číslic. Tvorí adresu firmy v sieti Peppol.")
    return f"{SK_DIC_SCHEME}:{dic}"


# ---------- stored connection ----------

_lock = threading.Lock()


def _path(slug: str) -> Path:
    return db.DATA_DIR / "peppol" / f"{slug}.json"


def connection(slug: str) -> Connection | None:
    try:
        saved = Connection(**json.loads(_path(slug).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None
    return saved if saved.connector in connectors() else None


def _write(slug: str, saved: Connection) -> None:
    path = _path(slug)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # a temporary file is readable only by its owner and the rename keeps that
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as file:
            temp_path = Path(file.name)
            try:
                json.dump(asdict(saved), file, ensure_ascii=False)
                file.close()
                temp_path.replace(path)
            finally:
                temp_path.unlink(missing_ok=True)
    except OSError as exc:
        raise PeppolError("Pripojenie poštára sa nepodarilo uložiť.") from exc


def _now() -> str:
    return datetime.now().isoformat(timespec="minutes")


def connect(slug: str, connector_id: str, client_id: str, client_secret: str, settings: dict[str, str]) -> Connection:
    """A company the postman does not serve yet gets connected as well, only its state says so."""
    connector = connectors().get(connector_id)
    if not connector:
        raise PeppolError("Tohto poštára aplikácia nepozná.")
    own = participant(settings)
    previous = connection(slug)
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if (not client_secret and previous
            and (previous.connector, previous.client_id) == (connector_id, client_id)):
        client_secret = previous.client_secret
    if not client_id or not client_secret:
        raise PeppolError("Zadaj Client ID aj Client secret API kľúča od poštára.")
    try:
        client_id = str(uuid.UUID(client_id))
    except ValueError:
        raise PeppolError("Client ID je identifikátor API kľúča v tvare xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx, "
                          "nie e-mail ani názov kľúča.") from None
    if not re.fullmatch(r"[!-~]+", client_secret):
        raise PeppolError("Client secret obsahuje nepovolené znaky. Skopíruj ho znova celý.")
    access = Access(client_id, client_secret, own)
    connector.login(access)
    found = connector.status(access)
    saved = Connection(connector_id, client_id, client_secret, own, found.state, found.holder, _now())
    with _lock:
        _write(slug, saved)
    return saved


def refresh(slug: str, settings: dict[str, str]) -> Connection:
    """Ask the postman again, e.g. after it was chosen on the portal of the tax office."""
    saved = connection(slug)
    if not saved:
        raise PeppolError("Poštár nie je pripojený.")
    if saved.participant != participant(settings):
        raise PeppolError("DIČ firmy sa od pripojenia zmenilo. Pripoj poštára znova.")
    found = connectors()[saved.connector].status(saved.access)
    renewed = replace(saved, state=found.state, holder=found.holder, checked_at=_now())
    with _lock:
        if connection(slug) != saved:  # disconnected or replaced in the meantime
            raise PeppolError("Pripojenie sa medzitým zmenilo. Obnov stránku.")
        _write(slug, renewed)
    return renewed


def disconnect(slug: str) -> None:
    """Forget the access. The company stays registered with the postman."""
    with _lock:
        _path(slug).unlink(missing_ok=True)
