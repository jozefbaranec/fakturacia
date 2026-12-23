"""Bank connections shared by all banks: the connector interface, access data and loading of payments.

A connector only talks to its bank. The access data of every company are kept in
data/bank/<slug>/<connector>.json, outside its database, exports and e-mail backups."""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import db, version

AUTH_TIMEOUT = 600
FIRST_LOAD_DAYS = 89  # Fio banka locks movements older than 90 days
OVERLAP_DAYS = 7  # banks may book a payment with an earlier date
MAX_HISTORY_DAYS = 450


# Offered in the settings. A connector belongs to one of them through Connector.bank.
BANKS = ("365.bank", "BKS Bank", "ČSOB", "Fio banka", "mBank", "Prima banka", "Raiffeisen banka",
         "Slovenská sporiteľňa", "Tatra banka", "UniCredit Bank", "VÚB banka")


class BankError(ValueError):
    pass


class ConsentExpired(BankError):
    """The user has to connect the bank again."""


@dataclass(frozen=True)
class Account:
    id: str
    iban: str
    currency: str = "EUR"
    name: str = ""
    bank_code: str = ""
    consent_until: str = ""  # ISO date, empty when the bank does not tell

    @property
    def expired(self) -> bool:
        return bool(self.consent_until) and self.consent_until < date.today().isoformat()


@dataclass(frozen=True)
class Movement:
    """One booked movement on an account; the amount is negative for an outgoing one."""
    bank_id: str
    booked_on: date
    amount: Decimal
    currency: str
    counterparty_name: str = ""
    counterparty_iban: str = ""
    variable_symbol: str = ""
    message: str = ""


@dataclass
class Access:
    """Credentials a connector works with. renew() keeps the ones the bank replaced."""
    credentials: dict = field(repr=False)
    on_renew: Callable[[dict], None] | None = field(default=None, repr=False)

    def renew(self, credentials: dict) -> None:
        self.credentials = credentials
        if self.on_renew:
            self.on_renew(credentials)


class Connector(ABC):
    id: str
    label: str
    bank: str  # name in the list of banks; more connectors of one bank are its environments
    environment = ""  # what the switch between them says
    dev_only = False
    needs_client = False  # the user enters client_id and client_secret issued by the bank
    needs_token = False  # the user enters a token created in the internet banking
    pause = 0  # seconds the bank requires between two requests
    guide = ""  # how to get them: name of a template in app/templates/bank_guides/

    def authorize(self, values: dict, callback_url: str, state: str) -> tuple[str, dict] | None:
        """URL of the bank's consent page and data for finish(); None when no page is needed."""
        return None

    def finish(self, context: dict, code: str) -> dict:
        """Credentials obtained with the code from the consent page."""
        return context

    def disconnect(self, access: Access) -> None:
        """Called after the stored access was deleted."""

    @abstractmethod
    def accounts(self, access: Access) -> list[Account]: ...

    @abstractmethod
    def movements(self, access: Access, account: Account, since: date) -> list[Movement]:
        """Booked movements since the date, inclusive."""


def connectors() -> dict[str, Connector]:
    """Connectors offered by this copy. Test ones would mix made-up payments into real invoices."""
    from . import fio, tatrabanka, testbank

    found = [tatrabanka.PRODUCTION, tatrabanka.SANDBOX, fio.CONNECTOR, testbank.CONNECTOR]
    return {c.id: c for c in found if version.CURRENT.is_dev or not c.dev_only}


def names() -> list[str]:
    """Banks to choose from; the ones only a connector knows are at the end."""
    return list(dict.fromkeys([*BANKS, *(c.bank for c in connectors().values())]))


def listed(name: str) -> str:
    """The offered bank the user's text means, e.g. "Tatra banka, a.s."; empty for another one."""
    def plain(text: str) -> str:
        return re.sub(r"[,\s]+a\.?\s*s\.?$", "", text.strip().casefold())

    return next((n for n in names() if plain(n) == plain(name)), "")


def _connector(connector_id: str) -> Connector:
    try:
        return connectors()[connector_id]
    except KeyError:
        raise BankError("Toto pripojenie na banku aplikácia nepozná.") from None


# ---------- stored connections ----------

@dataclass(frozen=True)
class Connection:
    connector: str
    connected_at: str
    credentials: dict = field(repr=False)
    accounts: tuple[Account, ...] = ()
    synced: dict = field(default_factory=dict)  # IBAN → date of the last load without a gap
    last_sync: str = ""
    error: str = ""
    consent_expired: bool = False

    @property
    def needs_consent(self) -> bool:
        return self.consent_expired or any(a.expired for a in self.accounts)

    @property
    def consent_until(self) -> str:
        return min((a.consent_until for a in self.accounts if a.consent_until), default="")

    @property
    def since(self) -> date:
        """Where the next load should start so that nothing is missed."""
        today = date.today()
        starts = [date.fromisoformat(self.synced[a.iban]) - timedelta(days=OVERLAP_DAYS)
                  if a.iban in self.synced else today - timedelta(days=FIRST_LOAD_DAYS)
                  for a in self.accounts]
        return max(min(starts, default=today), earliest_date())


_lock = threading.Lock()
_sync_lock = threading.Lock()


def earliest_date() -> date:
    return date.today() - timedelta(days=MAX_HISTORY_DAYS)


def _path(slug: str, connector_id: str) -> Path:
    return db.DATA_DIR / "bank" / slug / f"{connector_id}.json"


def connection(slug: str, connector_id: str) -> Connection | None:
    try:
        saved = json.loads(_path(slug, connector_id).read_text(encoding="utf-8"))
        return Connection(**saved | {"accounts": tuple(Account(**a) for a in saved["accounts"])})
    except (OSError, ValueError, TypeError, KeyError):
        return None


def connections(slug: str) -> dict[str, Connection]:
    return {i: found for i in connectors() if (found := connection(slug, i))}


def _write(slug: str, saved: Connection) -> None:
    path = _path(slug, saved.connector)
    path.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as file:
            temp_path = Path(file.name)
            try:
                json.dump(asdict(saved), file, ensure_ascii=False)
                file.close()
                temp_path.replace(path)
            finally:
                temp_path.unlink(missing_ok=True)
    except OSError as exc:
        raise BankError("Pripojenie banky sa nepodarilo uložiť.") from exc


def _update(slug: str, original: Connection, **changes) -> None:
    """Change the stored connection, unless it was disconnected or replaced in the meantime."""
    with _lock:
        current = connection(slug, original.connector)
        if current and current.connected_at == original.connected_at:
            _write(slug, replace(current, **changes))


# ---------- connecting ----------

@dataclass
class _Pending:
    state: str
    callback_url: str
    context: dict = field(repr=False)
    expires: float
    used: bool = False


_pending: dict[tuple[str, str], _Pending] = {}


def authorization_pending() -> bool:
    """Whether the user may still be on the bank's page, about to return to the callback."""
    now = time.monotonic()
    return any(not p.used and p.expires > now for p in list(_pending.values()))


def start(slug: str, connector_id: str, values: dict[str, str], callback_url: str) -> tuple[str, str] | None:
    """(URL of the bank's page, state), or None when the bank got connected right away."""
    connector = _connector(connector_id)
    credentials = {}
    previous = connection(slug, connector_id)
    saved = previous.credentials if previous else {}
    if connector.needs_client:
        client_id = values.get("client_id", "").strip() or saved.get("client_id", "")
        client_secret = values.get("client_secret", "").strip()
        if not client_secret and client_id == saved.get("client_id"):
            client_secret = saved.get("client_secret", "")
        if not client_id or not client_secret:
            raise BankError("Zadaj Client ID aj Client secret aplikácie z portálu banky.")
        credentials = {"client_id": client_id, "client_secret": client_secret}
    if connector.needs_token:
        token = values.get("token", "").strip() or saved.get("token", "")
        if not token:
            raise BankError("Zadaj token z internet bankingu.")
        credentials = {"token": token}
    state = secrets.token_urlsafe(32)
    found = connector.authorize(credentials, callback_url, state)
    if found is None:
        _save_new(slug, connector, credentials)
        return None
    url, context = found
    now = time.monotonic()
    with _lock:
        for key in [key for key, p in _pending.items() if p.expires <= now]:
            del _pending[key]
        _pending[slug, connector_id] = _Pending(state, callback_url, context, now + AUTH_TIMEOUT)
    return url, state


def finish(slug: str, connector_id: str, callback_url: str, state: str, browser_state: str, code: str) -> None:
    connector, key = _connector(connector_id), (slug, connector_id)
    with _lock:
        pending = _pending.get(key)
        if (not pending or pending.used or pending.expires <= time.monotonic()
                or not state or state != browser_state or state != pending.state
                or callback_url != pending.callback_url):
            raise BankError("Pripojenie banky vypršalo alebo je neplatné. Spusti ho znova v nastaveniach.")
        pending.used = True
    try:
        if not code:
            raise BankError("Banka nepotvrdila prístup k účtu. Pripojenie nebolo dokončené.")
        _save_new(slug, connector, connector.finish(pending.context, code), pending)
    finally:
        with _lock:
            if _pending.get(key) is pending:
                del _pending[key]


def _save_new(slug: str, connector: Connector, credentials: dict, pending: _Pending | None = None) -> None:
    access = Access(credentials)
    accounts = connector.accounts(access)
    if not accounts:
        raise BankError("Banka nesprístupnila žiadny účet. Pripoj ju znova a vyber aspoň jeden.")
    with _lock:
        if pending and _pending.get((slug, connector.id)) is not pending:
            raise BankError("Toto pripojenie banky už bolo zrušené.")
        # after a renewed consent the next load continues where the last one ended
        previous = connection(slug, connector.id)
        _write(slug, Connection(connector.id, datetime.now().isoformat(), access.credentials, tuple(accounts),
                                previous.synced if previous else {}, previous.last_sync if previous else ""))


def disconnect(slug: str, connector_id: str) -> None:
    """Forget the access. Payments already loaded stay in the company database."""
    connector = _connector(connector_id)
    with _lock:
        _pending.pop((slug, connector_id), None)
        saved = connection(slug, connector_id)
        _path(slug, connector_id).unlink(missing_ok=True)
    if saved:
        connector.disconnect(Access(saved.credentials))


# ---------- loading payments ----------

def sync(slug: str, connector_id: str, since: date | None = None) -> int:
    """Load incoming payments of all accounts into the current company database; returns how many were new."""
    from . import bank_payments

    with _sync_lock:
        connector, saved = _connector(connector_id), connection(slug, connector_id)
        if not saved:
            raise BankError("Banka nie je pripojená. Pripoj ju v nastaveniach.")
        access = Access(saved.credentials, lambda renewed: _update(slug, saved, credentials=renewed))
        since = max(since or saved.since, earliest_date())
        added, synced, accounts = 0, dict(saved.synced), list(saved.accounts)
        try:
            accounts = connector.accounts(access)
            for account in accounts:
                if account.expired:
                    continue
                added += bank_payments.store(
                    connector.id, account.iban, with_ids(connector.movements(access, account, since)))
                # after a load that left a gap the next one must go back to where the previous ended
                if account.iban not in synced or since.isoformat() <= synced[account.iban]:
                    synced[account.iban] = date.today().isoformat()
            if expired := [a.iban for a in accounts if a.expired]:
                raise ConsentExpired(f"Súhlas s prístupom k účtu {', '.join(expired)} vypršal. "
                                     "Pripoj banku znova v nastaveniach.")
        except BankError as exc:
            _update(slug, saved, accounts=tuple(accounts), synced=synced, error=str(exc),
                    consent_expired=isinstance(exc, ConsentExpired))
            raise
        _update(slug, saved, accounts=tuple(accounts), synced=synced, error="", consent_expired=False,
                last_sync=datetime.now().isoformat(timespec="minutes"))
        return added


def with_ids(movements: list[Movement]) -> list[Movement]:
    """Movements without a bank identifier get one from their content. Identical ones of
    the same day are numbered, which is stable because a load always covers whole days."""
    seen, out = Counter(), []
    for m in movements:
        if not m.bank_id:
            content = json.dumps([m.booked_on.isoformat(), str(m.amount), m.currency, m.counterparty_iban,
                                  m.counterparty_name, m.variable_symbol, m.message])
            seen[content] += 1
            m = replace(m, bank_id="#" + sha256(f"{content}{seen[content]}".encode()).hexdigest())
        out.append(m)
    return out
