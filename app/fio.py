"""Fio banka: FIO API Bankovníctvo 1.9, read with a token of one account.

https://www.fio.cz/docs/cz/API_Bankovnictvi.pdf. Read-only: only the movements of a period
are requested. The token is a part of the address, so an address must never get into
an error or a log."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import requests

from .banks import Access, Account, BankError, Connector, ConsentExpired, Movement

BASE = "https://fioapi.fio.cz/v1/rest/periods/"
TIMEOUT = 90  # an unknown token is refused only after a long while
ERRORS = {
    409: "Fio banka dovoľuje jedno načítanie za 30 sekúnd. Chvíľu počkaj a skús to znova.",
    413: "Fio banka naraz vydá najviac 50 000 pohybov. Skús kratšie obdobie.",
    422: "Fio banka vydá pohyby staršie ako 90 dní až po odomknutí. V internet bankingu otvor Nastavenia → API, "
         "klikni pri tokene na zámok, potvrď to a do 10 minút načítaj platby znova. Alebo zvoľ neskorší dátum.",
}

# urllib3 writes addresses into its debug records and some warnings
logging.getLogger("urllib3.connectionpool").addFilter(lambda record: "/v1/rest/" not in record.getMessage())


class Fio(Connector):
    id = "fio"
    label = "Fio banka"
    bank = "Fio banka"
    needs_token = True
    guide = "fio"
    pause = 30

    def authorize(self, values: dict, callback_url: str, state: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9]+", values["token"]):
            raise BankError("Token z Fio banky má iba písmená a číslice. Skopíruj ho znova celý.")

    def accounts(self, access: Access) -> list[Account]:
        # A token belongs to one account. It is asked only once, because the bank
        # would refuse the movements requested right after it.
        if "account" not in access.credentials:
            info, _ = _statement(access, date.today())
            try:
                account = {"id": str(info["accountId"]), "iban": info["iban"], "currency": info["currency"]}
            except (KeyError, TypeError) as exc:
                raise BankError("Fio banka vrátila neočakávané údaje o účte.") from exc
            if not account["iban"] or not account["currency"]:
                raise BankError("Fio banka vrátila neočakávané údaje o účte.")
            access.renew(access.credentials | {"account": account})
        return [Account(**access.credentials["account"])]

    def movements(self, access: Access, account: Account, since: date) -> list[Movement]:
        info, transactions = _statement(access, since)
        try:
            if info["iban"] != account.iban:
                raise BankError("Fio banka vrátila pohyby iného účtu. Pripoj ju znova v nastaveniach.")
            return [_movement(t) for t in transactions]
        except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation) as exc:
            if isinstance(exc, BankError):
                raise
            raise BankError("Fio banka vrátila neočakávaný tvar pohybov.") from exc


def _statement(access: Access, since: date) -> tuple[dict, list[dict]]:
    """Account information and its movements since the date."""
    url = f"{BASE}{access.credentials['token']}/{since.isoformat()}/{date.today().isoformat()}/transactions.json"
    try:
        response = requests.request("GET", url, timeout=TIMEOUT, allow_redirects=False)
    except requests.RequestException:
        # "from None", the original error contains the address with the token
        raise BankError("Fio banka neodpovedá. Skontroluj internet a skús to neskôr.") from None
    if response.status_code == 500:  # how the bank answers to an unknown or inactive token
        raise ConsentExpired("Fio banka token neprijala. Nový token začne fungovať 5 minút po potvrdení. "
                             "Ak je starší, over v internet bankingu, či ešte platí, a prípadne vytvor nový.")
    if response.status_code != 200:
        raise BankError(ERRORS.get(response.status_code,
                                   f"Fio banka odmietla načítanie (HTTP {response.status_code})."))
    try:
        statement = response.json(parse_float=Decimal)["accountStatement"]
        return statement["info"], (statement.get("transactionList") or {}).get("transaction") or []
    except (ValueError, KeyError, TypeError, AttributeError):
        raise BankError("Fio banka vrátila neočakávanú odpoveď.") from None


def _movement(t: dict) -> Movement:
    def column(number: int):
        found = (t.get(f"column{number}") or {}).get("value")
        return "" if found is None else found

    def text(number: int) -> str:
        return str(column(number)).strip()

    account, bank_code = text(2), text(3)
    if bank_code and not re.match(r"[A-Z]{2}\d\d", account):  # a domestic number, not an IBAN
        account = f"{account}/{bank_code}" if account else ""
    reference = re.search(r"/VS(\d+)", text(27))
    return Movement(
        bank_id=text(22),
        booked_on=_day(column(0)),
        amount=Decimal(str(column(1))),
        currency=t["column14"]["value"],
        counterparty_name=text(10),
        counterparty_iban=account,
        variable_symbol=text(5) or (reference[1] if reference else ""),
        message=text(16),
    )


def _day(value: str | int) -> date:
    """The manual describes 2012-07-27+0200, its example has milliseconds of the local midnight."""
    if isinstance(value, int):
        # midnight in Prague is 22:00 or 23:00 UTC of the previous day
        return (datetime.fromtimestamp(value / 1000, timezone.utc) + timedelta(hours=2)).date()
    return date.fromisoformat(value[:10])


CONNECTOR = Fio()
