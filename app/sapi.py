"""SAPI-SK 1.0: the national interface between an invoicing program and a digital postman.

https://sapi-sk.sk. Only what the standard defines belongs here, so that another certified
postman needs just an address. Extensions of one postman are in its own module, e.g. app/verteco.py."""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from urllib.parse import quote

import requests

TIMEOUT = 60  # sending waits until the postman hands the document over
PAGE_SIZE = 200
MAX_PAGES = 500
TOKEN_RESERVE = 60  # seconds before the end when a token is no longer used

INVOICE = ("urn:oasis:names:specification:ubl:schema:xsd:Invoice-2::Invoice##"
           "urn:cen.eu:en16931:2017#compliant#urn:fdc:peppol.eu:2017:poacc:billing:3.0::2.1")
BILLING = "urn:fdc:peppol.eu:2017:poacc:billing:01:1.0"

WIPED = "SAPI-RES-002"  # the content of a document is no longer with the postman

ERRORS = {
    "SAPI-AUTH-001": "Poštár neprijal prístupové údaje. Skontroluj, či Client ID aj Client secret patria k tomu "
                     "istému API kľúču a k zvolenej prevádzke.",
    "SAPI-AUTH-002": "Prihlásenie k poštárovi vypršalo. Skús to znova.",
    "SAPI-PROC-003": "Pod týmto číslom už poštár eviduje inú faktúru. Pozri si ju v jeho portáli.",
    WIPED: "Obsah staršieho dokladu už poštár vymazal, preto sa nedá stiahnuť.",
    "SAPI-AUTH-003": "API kľúč nemá prístup k tejto firme alebo operácii, prípadne odosielanie ešte nie je odomknuté.",
}


class PeppolError(ValueError):
    """retryable: the same request may succeed later. After sending it also means that the result
    is unknown, so the document must be sent again only with the same idempotency key."""

    def __init__(self, message: str, code: str = "", retryable: bool = False, status: int = 0):
        super().__init__(message)
        self.code, self.retryable, self.status = code, retryable, status


@dataclass(frozen=True)
class Access:
    client_id: str
    client_secret: str = field(repr=False)
    participant: str  # own Peppol ID, e.g. 0245:2020123456


@dataclass(frozen=True)
class Sent:
    """Answer to a sent document. Accepted does not mean delivered."""
    id: str
    accepted: bool
    detail: str = ""
    undeliverable: bool = False  # taken over, but the recipient cannot get it yet
    retrying: bool = False
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Received:
    id: str
    type_id: str
    sender: str
    received_at: str
    number: str = ""  # an extension, the standard does not have it


@dataclass(frozen=True)
class Downloaded:
    xml: bytes
    available_until: str = ""  # an extension: when the postman wipes the content, empty when unknown or never


class Sapi:
    id: str
    label: str
    environment: str
    base: str  # address without /sapi

    # ---------- the four document operations ----------

    def send(self, access: Access, xml: bytes, *, document_id: str, receiver: str, idempotency_key: str,
             type_id: str = INVOICE, process_id: str = BILLING) -> Sent:
        """The key has to stay the same for the same invoice, then it cannot leave twice."""
        payload = xml.decode("utf-8")
        answer = self._call("POST", "/sapi/document/send", access, headers={"Idempotency-Key": idempotency_key}, json={
            "metadata": {
                "documentId": document_id, "documentTypeId": type_id, "processId": process_id,
                "senderParticipantId": access.participant, "receiverParticipantId": receiver,
                "creationDateTime": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            },
            "payload": payload, "payloadFormat": "XML", "checksum": sha256(payload.encode()).hexdigest(),
        })
        status = answer.get("status")
        if status not in ("ACCEPTED", "REJECTED") or not answer.get("providerDocumentId"):
            raise _unexpected()
        return Sent(str(answer["providerDocumentId"]), status == "ACCEPTED", str(answer.get("detail") or ""),
                    answer.get("undeliverable") is True, answer.get("retrying") is True,
                    texts(answer.get("warnings")))

    def received(self, access: Access, *, everything: bool = False) -> list[Received]:
        """Documents not acknowledged yet, or all of them, the oldest first. All pages are read before anything can be
        acknowledged, because that would shift the following ones."""
        found, page = {}, None
        for _ in range(MAX_PAGES):
            params = ({"limit": PAGE_SIZE} | ({} if everything else {"status": "received"})
                      | ({"pageToken": page} if page else {}))
            answer = self._call("GET", "/sapi/document/receive", access, params=params)
            try:
                for d in answer["documents"]:
                    found[d["documentId"]] = Received(d["documentId"], d["documentTypeId"], d["senderParticipantId"],
                                                      d["creationDateTime"], str(d.get("invoiceNumber") or ""))
            except (KeyError, TypeError, AttributeError):
                raise _unexpected() from None
            page = answer.get("nextPageToken")
            if not page:
                return list(found.values())
        raise PeppolError("Poštár vrátil priveľa strán prijatých dokladov.")

    def download(self, access: Access, document_id: str) -> Downloaded:
        answer = self._call("GET", f"/sapi/document/receive/{quote(document_id, safe='')}", access)
        payload = answer.get("payload")
        if not isinstance(payload, str) or not payload:
            raise _unexpected()
        try:
            return Downloaded(payload.encode(), self._available_until(answer))
        except UnicodeEncodeError:
            raise _unexpected() from None

    def _available_until(self, answer: dict) -> str:
        return ""

    def acknowledge(self, access: Access, document_id: str) -> None:
        """Only after the document was stored: then it is not offered again."""
        self._call("POST", f"/sapi/document/receive/{quote(document_id, safe='')}/acknowledge", access)

    # ---------- transport ----------

    def login(self, access: Access) -> None:
        """Check the credentials with the postman, not with a token from earlier."""
        self._token(access, renew=True)

    def _token(self, access: Access, renew: bool = False) -> str:
        key = (self.base, access.client_id, sha256(access.client_secret.encode()).hexdigest())
        with _tokens_lock:
            token, expires = _tokens.get(key, ("", 0.0))
        if token and not renew and expires > time.monotonic():
            return token
        started = time.monotonic()
        answer = self._answer(self._request("POST", "/sapi/auth/token", json={
            "client_id": access.client_id, "client_secret": access.client_secret,
            "grant_type": "client_credentials"}))
        try:
            token, expires = answer["access_token"], started + int(answer["expires_in"]) - TOKEN_RESERVE
        except (KeyError, TypeError, ValueError):
            raise _unexpected() from None
        if not isinstance(token, str) or not token:
            raise _unexpected()
        with _tokens_lock:
            _tokens[key] = token, expires
        return token

    def _call(self, method: str, path: str, access: Access, *, headers: Mapping[str, str] | None = None,
              **kwargs) -> dict:
        for renew in (False, True):
            response = self._request(method, path, headers={
                "Authorization": f"Bearer {self._token(access, renew)}",
                "X-Peppol-Participant-Id": access.participant, **(headers or {})}, **kwargs)
            if response.status_code != 401:
                break
        return self._answer(response)

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        try:
            return requests.request(method, self.base + path, timeout=TIMEOUT, allow_redirects=False, **kwargs)
        except requests.RequestException:
            raise PeppolError("Poštár neodpovedá. Skontroluj internet a skús to neskôr.", retryable=True) from None

    @staticmethod
    def _answer(response: requests.Response) -> dict:
        found = _json(response)
        if response.status_code not in (200, 201, 202):
            raise error(response.status_code, found, response.headers)
        if not isinstance(found, dict):
            raise _unexpected()
        return found


_tokens: dict[tuple[str, str, str], tuple[str, float]] = {}  # only in memory
_tokens_lock = threading.Lock()


def _json(response: requests.Response):
    try:
        return response.json()
    except ValueError:
        return None


def _unexpected() -> PeppolError:
    return PeppolError("Poštár vrátil neočakávanú odpoveď.")


def error(status: int, found, headers: Mapping[str, str]) -> PeppolError:
    """The standard has an object under "error"; outages in front of the interface answer without JSON."""
    details = found.get("error") if isinstance(found, dict) else None
    details = details if isinstance(details, dict) else {}
    code = str(details.get("code") or "")
    retryable = details.get("retryable") is True or status == 429 or status in (502, 503, 504)
    if status == 429:
        wait = headers.get("Retry-After", "")
        text = f"Poštár dostal priveľa požiadaviek. Skús to znova o {wait} s." if wait.isdigit() else \
            "Poštár dostal priveľa požiadaviek. Skús to neskôr."
    elif code in ERRORS:
        text = ERRORS[code]
    elif status == 401:
        text = ERRORS["SAPI-AUTH-001"]
    elif details.get("message"):
        text = f"Poštár odmietol požiadavku: {details['message']} ({code or f'HTTP {status}'})"
    elif retryable:
        text = "Služba poštára je dočasne nedostupná. Skús to neskôr."
    else:
        text = f"Poštár odmietol požiadavku (HTTP {status})."
    return PeppolError(text, code, retryable, status)


def texts(values) -> tuple[str, ...]:
    return tuple(str(v) for v in values) if isinstance(values, list) else ()
