"""Weekly average fuel prices of the Statistical Office of the Slovak Republic (STATdata, table sp0207ts).
The act takes the price valid when the trip starts (§ 7)."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date

from . import tls
from .calc import dec

PAGE = "https://statdata.statistics.sk/public/ui/dc/domov/data-view/view/sp0207ts?lang=sk"
# the address its "Otvorené dáta" generates, limited to one year
URL = ("https://statdata.statistics.sk/public/api/dc/opendata/cube/dataset/sp0207ts/rows/e_coicop%2CSOURCE_ORDER%2Call"
       "~e_unit%2CASC_INDEX%2Call/columns/e_year%2CDESC_INDEX%2C{year}~e_week%2CDESC_INDEX%2Call~e_datefrom%2CDESC_INDEX%2Call"
       "~e_dateto%2CDESC_INDEX%2Call/context/e_indic%2CSOURCE_ORDER%2CU_SP_0001?lang=SK&type=JSON")
TIMEOUT = 20
CACHE_TTL = 6 * 3600
FAILED_TTL = 60  # seconds without another attempt, every one can take as long as TIMEOUT
MAX_BYTES = 5_000_000
# The first one is the usual choice. For electricity there is none, the prices differ too much.
KINDS = {
    "petrol": {"CP_07202102": "Benzín 95", "CP_07202103": "Benzín 98", "CP_07202117": "Prémiový benzín 98 – 100"},
    "diesel": {"CP_07202105": "Nafta", "CP_07202118": "Prémiová nafta"},
    "lpg": {"CP_07202104": "LPG"},
    "cng": {"CP_07202107": "CNG"},
    "electricity": {"CP_07202113": "AC nabíjanie", "CP_07202114": "DC nabíjanie", "CP_07202115": "Ultra nabíjanie"},
}


class PriceError(Exception):
    """The prices are not available, the message is for the user."""


@dataclass
class Week:
    start: date
    end: date
    prices: dict[str, str]  # code of the fuel: EUR for a litre, kg or kWh


_cache: dict[int, tuple[float, list[Week]]] = {}
_failed: dict[int | None, float] = {}  # year: when it failed, None: the office does not answer at all
_lock = threading.Lock()
_UNAVAILABLE = "Ceny zo Štatistického úradu sa nepodarilo načítať. Skús to neskôr alebo cenu zadaj ručne."


def retry() -> None:
    """The user asks for the prices again, so do not wait after a failure."""
    _failed.clear()


def _download(year: int) -> list[dict]:
    request = urllib.request.Request(URL.format(year=year), headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT, context=tls.context()) as r:
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("too long")
    return json.loads(data)


def _day(text: str) -> date:
    day, month, year = text.split(".")
    return date(int(year), int(month), int(day))


def weeks(year: int) -> list[Week]:
    """The oldest first."""
    with _lock:
        if (cached := _cache.get(year)) and time.monotonic() - cached[0] < CACHE_TTL:
            return cached[1]
        if any(year_ in _failed and time.monotonic() - _failed[year_] < FAILED_TTL for year_ in (None, year)):
            raise PriceError(_UNAVAILABLE)
        found: dict[date, Week] = {}
        try:
            for r in _download(year):
                week = found.setdefault(_day(r["e_datefrom_code"]), Week(_day(r["e_datefrom_code"]), _day(r["e_dateto_code"]), {}))
                if r["value"] not in (".", "", None) and dec(r["value"]) > 0:  # a dot: not published
                    week.prices[r["e_coicop_code"]] = str(dec(r["value"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            unreachable = isinstance(e, OSError) and not isinstance(e, urllib.error.HTTPError)
            _failed[None if unreachable else year] = time.monotonic()
            raise PriceError(_UNAVAILABLE) from e
        result = [found[day] for day in sorted(found)]
        _cache[year] = (time.monotonic(), result)
        return result


def on_day(fuel: str, day: date) -> dict:
    """What the trip form shows. chosen: the price to fill in, empty when the user has to decide."""
    kinds = KINDS[fuel]
    year = day.isocalendar().year  # the last days of December can belong to the first week of the next year
    known = [w for w in weeks(year) if any(code in w.prices for code in kinds)]
    week = next((w for w in known if w.start <= day <= w.end), None)
    if not week:
        last = known[-1] if known else next((w for w in reversed(weeks(year - 1)) if any(c in w.prices for c in kinds)), None)
        if last and last.end < day:
            raise PriceError(f"Cenu pre {day:%d.%m.%Y} úrad ešte nezverejnil, posledná je za týždeň do {last.end:%d.%m.%Y}. "
                             "Doplň ju, keď vyjde.")
        raise PriceError(f"Cenu pre {day:%d.%m.%Y} úrad nemá.")
    options = [{"label": label, "price": week.prices[code].replace(".", ",")} for code, label in kinds.items() if code in week.prices]
    usual = fuel != "electricity" and next(iter(kinds)) in week.prices
    return {"week": f"{week.start:%d.%m.} – {week.end:%d.%m.%Y}", "options": options, "chosen": options[0]["price"] if usual else ""}
