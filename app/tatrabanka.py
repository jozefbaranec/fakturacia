"""Tatra banka: Premium API – Accounts 3.2.1, used as FAC (a company reading its own accounts).

https://developer.tatrabanka.sk → Dokumentácia → Premium API - Accounts. Read-only: the
only scope is PREMIUM_AIS. Accounts of other banks added in the consent work as well."""

from __future__ import annotations

import base64
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from secrets import token_urlsafe
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import requests

from .banks import Access, Account, BankError, Connector, ConsentExpired, Movement

SCOPE = "PREMIUM_AIS"
TIMEOUT = 30
PAGE_SIZE = 500
MAX_PAGES = 200
OTHER_BANKS_HISTORY = timedelta(days=390)  # 13 months, accounts of Tatra banka have 15
RECONNECT = "Súhlas s prístupom k účtu vypršal alebo bol zrušený. Pripoj banku znova v nastaveniach."


class TatraBanka(Connector):
    bank = "Tatra banka"
    needs_client = True
    guide = "tatrabanka"

    def __init__(self, connector_id: str, label: str, environment: str, path: str, dev_only: bool = False):
        self.id, self.label, self.environment, self.dev_only = connector_id, label, environment, dev_only
        self.base = f"https://api.tatrabanka.sk/premium/{path}"

    # ---------- authorization (OAuth 2.0 authorization code with PKCE) ----------

    def authorize(self, values: dict, callback_url: str, state: str) -> tuple[str, dict]:
        verifier = token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = urlencode({
            "client_id": values["client_id"], "response_type": "code", "redirect_uri": callback_url,
            "scope": SCOPE, "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        })
        return (f"{self.base}/auth/oauth/v2/authorize?{query}",
                values | {"code_verifier": verifier, "redirect_uri": callback_url})

    def finish(self, context: dict, code: str) -> dict:
        client = {k: context[k] for k in ("client_id", "client_secret")}
        return client | self._token(client, {
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": context["redirect_uri"], "code_verifier": context["code_verifier"],
        })

    def _token(self, client: dict, data: dict) -> dict:
        response = self._send("POST", "/auth/oauth/v2/token", data=data | {"scope": SCOPE},
                              auth=(client["client_id"], client["client_secret"]))
        body = _json(response) if response.content else {}
        if response.status_code != 200:
            error = body.get("error") if isinstance(body, dict) else None
            if error == "invalid_grant":
                raise ConsentExpired(RECONNECT)
            if error == "invalid_client" or response.status_code == 401:
                raise BankError("Tatra banka odmietla Client ID alebo Client secret. Skontroluj ich na portáli banky.")
            raise BankError(f"Tatra banka odmietla pripojenie (HTTP {response.status_code}).")
        try:
            return {"access_token": body["access_token"],
                    "refresh_token": body.get("refresh_token") or data.get("refresh_token", "")}
        except (KeyError, TypeError) as exc:
            raise BankError("Tatra banka vrátila neočakávanú odpoveď.") from exc

    # ---------- requests ----------

    def _send(self, method: str, path: str, **kwargs) -> requests.Response:
        try:
            return requests.request(method, self.base + path, timeout=TIMEOUT, allow_redirects=False, **kwargs)
        except requests.RequestException as exc:
            raise BankError("Tatra banka neodpovedá. Skontroluj internet a skús to neskôr.") from exc

    def _get(self, access: Access, path: str, params: dict | None = None) -> dict:
        def call():
            return self._send("GET", path, params=params, headers={
                "Authorization": f"Bearer {access.credentials['access_token']}",
                "X-Request-ID": str(uuid.uuid4()), "Accept": "application/json"})

        response = call()
        if response.status_code == 401:
            if not access.credentials.get("refresh_token"):
                raise ConsentExpired(RECONNECT)
            access.renew(access.credentials | self._token(access.credentials, {
                "grant_type": "refresh_token", "refresh_token": access.credentials["refresh_token"]}))
            response = call()
            if response.status_code == 401:
                raise ConsentExpired(RECONNECT)
        if response.status_code == 429:
            raise BankError("Tatra banka dočasne obmedzila počet požiadaviek. Skús to neskôr.")
        if response.status_code != 200:
            raise BankError(f"Tatra banka odmietla načítanie (HTTP {response.status_code}).")
        body = _json(response)
        if not isinstance(body, dict):
            raise BankError("Tatra banka vrátila neočakávanú odpoveď.")
        return body

    # ---------- data ----------

    def accounts(self, access: Access) -> list[Account]:
        body = self._get(access, "/v3/accounts", {"withBalance": "false"})
        try:
            return [Account(
                id=a["accountId"],
                iban=a["accountReference"].get("iban") or a["accountReference"].get("bban") or a["accountId"],
                currency=a["accountReference"].get("currency") or "EUR",
                name=a.get("displayName") or a.get("name") or "",
                bank_code=a.get("bankCode") or "",
                consent_until=(a.get("consentExpirationDate") or "")[:10],
            ) for a in body["accounts"] if a.get("status") != "deleted"]
        except (KeyError, TypeError, AttributeError) as exc:
            raise BankError("Tatra banka vrátila neočakávaný zoznam účtov.") from exc

    def movements(self, access: Access, account: Account, since: date) -> list[Movement]:
        if account.bank_code != "TBSK":
            since = max(since, date.today() - OTHER_BANKS_HISTORY)
        path = f"/v5/accounts/{quote(account.id, safe='')}/transactions"
        params = {"dateFrom": since.isoformat(), "bookingStatus": "booked", "pageSize": str(PAGE_SIZE)}
        found, cursors = [], set()
        for _ in range(MAX_PAGES):
            body = self._get(access, path, params)
            try:
                found += [_movement(t) for t in body.get("transactions") or []
                          if t.get("transactionState", "BOOKED") == "BOOKED"]
                following = ((body.get("_links") or {}).get("next") or {}).get("href")
            except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation) as exc:
                raise BankError("Tatra banka vrátila neočakávaný tvar pohybov.") from exc
            if not following:
                return found
            # Only the cursor is taken from the link, the token must not follow it to another address.
            query = parse_qs(urlsplit(following).query)
            cursor = {k: query[k][0] for k in ("entryReferenceFrom", "page") if k in query}
            key = tuple(cursor.items())
            if not cursor or key in cursors:
                break
            cursors.add(key)
            params = params | cursor
        raise BankError("Tatra banka nevrátila úplný zoznam pohybov. Skús kratšie obdobie.")


def _json(response: requests.Response):
    try:
        return response.json(parse_float=Decimal)
    except ValueError as exc:
        raise BankError(f"Tatra banka vrátila nečitateľnú odpoveď (HTTP {response.status_code}).") from exc


def _movement(t: dict) -> Movement:
    amount = Decimal(str(t["transactionAmount"]["amount"]))
    party = "debtor" if amount > 0 else "creditor"
    reference = re.search(r"/VS(\d+)", t.get("endToEndId") or "")
    account = t.get(f"{party}Account") or {}
    return Movement(
        bank_id=str(t.get("transactionId") or ""),
        booked_on=date.fromisoformat((t.get("bookingDate") or t["valueDate"])[:10]),
        amount=amount,
        currency=t["transactionAmount"]["currency"],
        counterparty_name=t.get(f"{party}Name") or "",
        counterparty_iban=account.get("iban") or account.get("bban") or "",
        variable_symbol=t.get("variableSymbol") or (reference[1] if reference else ""),
        message=t.get("remittanceInformationUnstructured") or "",
    )


PRODUCTION = TatraBanka("tatrabanka", "Tatra banka", "Skutočné účty", "production")
SANDBOX = TatraBanka("tatrabanka-sandbox", "Tatra banka – testovacie prostredie", "Testovacie prostredie", "sandbox",
                     dev_only=True)
