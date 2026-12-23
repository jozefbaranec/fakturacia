"""Per-company Gmail account: an app password for SMTP, or OAuth for the Gmail API."""

from __future__ import annotations

import base64
import json
import os
import threading
import time
from dataclasses import dataclass, field, replace
from email.message import EmailMessage
from email.policy import SMTP
from pathlib import Path
from tempfile import NamedTemporaryFile

from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from oauthlib.oauth2 import OAuth2Error
from requests import RequestException

from . import db

SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
EMAIL_SCOPE = "https://www.googleapis.com/auth/userinfo.email"
SCOPES = ("openid", EMAIL_SCOPE, SEND_SCOPE)
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
APP_PASSWORDS_URL = "https://myaccount.google.com/apppasswords"
AUTH_TIMEOUT = 600
TIMEOUT = 30
APP_PASSWORD_SETUP_ERROR = "Zadaj adresu Gmail a heslo aplikácie v nastaveniach e-mailu."
CLIENT_SETUP_ERROR = "Doplň údaje klienta Google OAuth do súboru .env a reštartuj aplikáciu."
TOKEN_ERRORS = {
    "invalid_client": "Google odmietol klienta OAuth (invalid_client). Over, že Client ID a celý Client secret patria tomu istému aktívnemu klientovi typu Desktop app.",
    "unauthorized_client": "Google nepovolil tomuto klientovi výmenu kódu (unauthorized_client). Over typ Desktop app v Google Cloud.",
    "invalid_grant": "Google odmietol autorizačný kód (invalid_grant). Spusti nové pripojenie účtu z nastavení e-mailu.",
    "redirect_uri_mismatch": "Google odmietol adresu návratu (redirect_uri_mismatch). Použi klienta typu Desktop app. Odmietnutá adresa: {redirect_uri}",
}


class GmailError(ValueError):
    pass


@dataclass(frozen=True)
class OAuthClient:
    client_id: str
    client_secret: str = field(repr=False)


@dataclass(frozen=True)
class Account:
    """Has either an app password, or the OAuth values."""
    email: str
    client_id: str = ""
    refresh_token: str = field(default="", repr=False)
    client_secret: str = field(default="", repr=False)
    app_password: str = field(default="", repr=False)


@dataclass
class PendingAuthorization:
    state: str
    flow: Flow
    expires: float
    used: bool = False


_pending: dict[str, PendingAuthorization] = {}
_lock = threading.Lock()


def _client() -> OAuthClient | None:
    client_id = os.environ.get("FAKTURACIA_GOOGLE_CLIENT_ID")
    client_secret = os.environ.get("FAKTURACIA_GOOGLE_CLIENT_SECRET")
    return OAuthClient(client_id, client_secret) if client_id and client_secret else None


def configured() -> bool:
    return _client() is not None


def _account_path(slug: str) -> Path:
    return db.DATA_DIR / "gmail" / f"{slug}.json"


def account(slug: str) -> Account:
    client = _client()
    try:
        saved = Account(**json.loads(_account_path(slug).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        saved = None
    if saved and saved.email:
        if saved.app_password:
            return saved
        if saved.refresh_token and not client:
            raise GmailError(CLIENT_SETUP_ERROR)
        if saved.refresh_token and saved.client_id == client.client_id:
            return replace(saved, client_secret=client.client_secret)
    raise GmailError("Pripoj účet Google v nastaveniach e-mailu." if client else APP_PASSWORD_SETUP_ERROR)


def _save_account(slug: str, values: dict[str, str]) -> None:
    """Replaces the previous account of the company, whichever way it was connected."""
    path = _account_path(slug)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as file:
        temp_path = Path(file.name)
        try:
            json.dump(values, file)
            file.close()
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)


def save_app_password(slug: str, email: str, app_password: str) -> None:
    with _lock:
        _pending.pop(slug, None)  # an unfinished OAuth connection must not replace this account
        try:
            _save_account(slug, {"email": email, "app_password": app_password})
        except OSError as exc:
            raise GmailError("Pripojenie Gmailu sa nepodarilo uložiť.") from exc


def start_authorization(slug: str, callback_url: str) -> tuple[str, str]:
    with _lock:
        client = _client()
        if not client:
            raise GmailError(CLIENT_SETUP_ERROR)
        flow = Flow.from_client_config({"installed": {
            "client_id": client.client_id,
            "client_secret": client.client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_uri": TOKEN_URL,
        }}, scopes=SCOPES, redirect_uri=callback_url, autogenerate_code_verifier=True)
        url, state = flow.authorization_url(prompt="select_account consent", access_type="offline")
        now = time.monotonic()
        for expired in [key for key, pending in _pending.items() if pending.expires <= now]:
            del _pending[expired]
        _pending[slug] = PendingAuthorization(state, flow, now + AUTH_TIMEOUT)
    return url, state


def authorization_pending() -> bool:
    """Whether the user may still be on Google's page, about to return to the callback."""
    now = time.monotonic()
    return any(not p.used and p.expires > now for p in list(_pending.values()))


def _exchange_code(flow: Flow, code: str) -> Credentials:
    try:
        flow.fetch_token(code=code, include_client_id=True, timeout=TIMEOUT)
    except OAuth2Error as exc:
        reason = TOKEN_ERRORS.get(exc.error, "Google odmietol výmenu autorizačného kódu za prístup ku Gmailu.")
        raise GmailError(reason.format(redirect_uri=flow.redirect_uri)) from exc
    except RequestException as exc:
        raise GmailError("Pri výmene autorizačného kódu sa nepodarilo spojiť s Googlom.") from exc
    except Warning as exc:
        # OAuthlib attaches the parsed token when Google returns a different set of scopes.
        # Validate what Google actually granted before using or storing the token.
        token = getattr(exc, "token", None)
        if not isinstance(token, dict) or not token.get("scope"):
            raise GmailError("Google vrátil neočakávanú odpoveď pri výmene autorizačného kódu.") from exc
        flow.oauth2session.token = token

    credentials = flow.credentials
    scopes = credentials.granted_scopes
    granted = set(credentials.scopes if scopes is None else scopes)
    if "email" in granted:
        granted.add(EMAIL_SCOPE)
    if not granted.issuperset(SCOPES):
        raise GmailError("Google neudelil potrebné oprávnenia. Pripoj účet znova a povoľ odosielanie cez Gmail aj prístup k e-mailovej adrese.")
    if not credentials.refresh_token:
        raise GmailError("Google neudelil trvalý prístup na odosielanie cez Gmail. Pripoj účet znova.")
    return credentials


def finish_authorization(slug: str, callback_url: str, state: str, browser_state: str, code: str) -> None:
    with _lock:
        pending = _pending.get(slug)
        if (not pending or pending.used or pending.expires <= time.monotonic()
                or not state or state != browser_state or state != pending.state
                or callback_url != pending.flow.redirect_uri):
            raise GmailError("Pripojenie účtu vypršalo alebo je neplatné. Spusti ho znova v nastaveniach e-mailu.")
        pending.used = True

    try:
        if not code:
            raise GmailError("Pripojenie účtu Google bolo zrušené.")
        credentials = _exchange_code(pending.flow, code)
        with AuthorizedSession(credentials) as session:
            response = session.get(USERINFO_URL, timeout=TIMEOUT)
            response.raise_for_status()
            profile = response.json()
        email = profile.get("email")
        if not email or not profile.get("email_verified"):
            raise GmailError("Google nevrátil overenú e-mailovú adresu.")
        with _lock:
            if _pending.get(slug) is not pending:
                raise GmailError("Toto pripojenie účtu už bolo zrušené. Skontroluj nastavenia e-mailu.")
            _save_account(slug, {"email": email, "client_id": credentials.client_id,
                                 "refresh_token": credentials.refresh_token})
    except (RequestException, TransportError, RefreshError) as exc:
        raise GmailError("Pri overovaní e-mailovej adresy sa nepodarilo načítať profil účtu Google.") from exc
    except OSError as exc:
        raise GmailError("Pripojenie Gmailu sa nepodarilo uložiť.") from exc
    finally:
        with _lock:
            if _pending.get(slug) is pending:
                del _pending[slug]


def disconnect(slug: str) -> None:
    with _lock:
        _pending.pop(slug, None)
        _account_path(slug).unlink(missing_ok=True)


def send(saved: Account, message: EmailMessage) -> None:
    credentials = Credentials(
        None, refresh_token=saved.refresh_token, token_uri=TOKEN_URL,
        client_id=saved.client_id, client_secret=saved.client_secret, scopes=SCOPES,
    )
    raw = base64.urlsafe_b64encode(message.as_bytes(policy=SMTP)).decode("ascii")
    try:
        with AuthorizedSession(credentials, refresh_timeout=TIMEOUT, max_refresh_attempts=0) as session:
            response = session.post(SEND_URL, json={"raw": raw}, timeout=TIMEOUT, allow_redirects=False)
        if response.status_code == 401:
            raise GmailError("Prístup ku Gmailu vypršal. Pripoj účet Google znova v nastaveniach e-mailu.")
        if not 200 <= response.status_code < 300:
            raise GmailError(f"Gmail API odmietlo odoslanie (HTTP {response.status_code}).")
    except RefreshError as exc:
        raise GmailError("Prístup ku Gmailu vypršal. Pripoj účet Google znova v nastaveniach e-mailu.") from exc
    except (RequestException, TransportError) as exc:
        raise GmailError("Gmail API neodpovedalo. Skontroluj priečinok Odoslané v Gmaile pred ďalším pokusom.") from exc
