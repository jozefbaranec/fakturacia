"""Reference exchange rates of the European Central Bank for meal allowances and receipts in another currency.
For allowances the act takes the rate valid on the first day of the month in which the trip started (§ 36 ods. 6). For
expenses of an ordinary trip it sets none, so receipts take the rule for postings: the month of the payment (§ 29 ods. 2)."""

from __future__ import annotations

import csv
import io
import re
import threading
import urllib.request
from datetime import date, timedelta
from decimal import Decimal

from . import tls
from .calc import dec

URL = "https://data-api.ecb.europa.eu/service/data/EXR/D.{currency}.EUR.SP00.A?startPeriod={first}&endPeriod={last}&format=csvdata"
TIMEOUT = 20
MAX_BYTES = 1_000_000
BACK = 10  # days without a rate before the first one of a month, the longest are at Christmas and Easter


class ExchangeError(ValueError):
    """The rate is not available, the message is for the user."""


_cache: dict[tuple[str, date], Decimal] = {}
_lock = threading.Lock()


def _download(currency: str, first: date, last: date) -> str:
    request = urllib.request.Request(URL.format(currency=currency, first=first, last=last), headers={"Accept": "text/csv"})
    with urllib.request.urlopen(request, timeout=TIMEOUT, context=tls.context()) as r:
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("too long")
    return data.decode()


def for_trip(currency: str, start: date) -> Decimal:
    """Units of the currency for 1 EUR on the first day of the month. On a weekend or a holiday the last published rate is still valid."""
    if not re.fullmatch("[A-Z]{3}", currency):  # read by AI, it goes to the address
        raise ExchangeError(f"Menu {currency} aplikácia nepozná. Sumu prepočítaj ručne.")
    day = start.replace(day=1)
    with _lock:
        if found := _cache.get((currency, day)):
            return found
        today = date.today()
        if day > today:
            raise ExchangeError(f"Kurz {currency} k {day:%d.%m.%Y} ešte nie je známy. Doplň ho, keď ho Európska centrálna banka zverejní.")
        try:
            rates = {date.fromisoformat(r["TIME_PERIOD"]): dec(r["OBS_VALUE"])
                     for r in csv.DictReader(io.StringIO(_download(currency, day - timedelta(days=BACK), day))) if r["OBS_VALUE"]}
            last = max(d for d in rates if d <= day)
            if rates[last] <= 0:
                raise ValueError("not a rate")
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise ExchangeError(f"Kurz {currency} sa z Európskej centrálnej banky nepodarilo načítať. Skús to neskôr alebo ho zadaj ručne.") from e
        if last < day == today and day.weekday() < 5:  # published in the afternoon
            raise ExchangeError(f"Kurz {currency} k {day:%d.%m.%Y} ešte nie je zverejnený. Skús to neskôr alebo ho zadaj ručne.")
        _cache[currency, day] = rates[last]
        return rates[last]
