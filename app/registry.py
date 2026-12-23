"""Company lookup in public registers: search by name, IČO or IČ DPH. Used for the
own company of a new billing profile and for partners.

Sources:
- RPO (Register právnických osôb, Štatistický úrad SR) – free, no key. Name, IČO,
  registered address, register entry. No DIČ / IČ DPH. Name search takes seconds.
- Autoform (Slovensko.Digital) – used instead of RPO when FAKTURACIA_AUTOFORM_TOKEN
  is set. Fast prefix search, also DIČ and IČ DPH.
- VIES (EU) – a query that looks like an IČ DPH. Name and address of any EU VAT payer;
  for a Slovak one IČO and register entry are added from the register above.
"""
from __future__ import annotations

import datetime
import email.utils
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass

from . import tls, vies

RPO_URL = "https://api.statistics.sk/rpo/v1/search"
AUTOFORM_URL = "https://autoform.ekosystem.slovensko.digital/api/corporate_bodies/search"
TIMEOUT = 20
LIMIT = 10
CACHE_TTL = 15 * 60
MIN_QUERY = 3
RETRY_MAX_WAIT = 5      # a Retry-After up to this many seconds is waited out and retried once
COOLDOWN_DEFAULT = 30   # seconds to leave a register alone after 429 without a usable Retry-After
COOLDOWN_MAX = 10 * 60

# ISO 3166 numeric → alpha-2 for the countries a Slovak register realistically lists.
_COUNTRIES = {"703": "SK", "203": "CZ", "040": "AT", "276": "DE", "348": "HU", "616": "PL",
              "804": "UA", "826": "GB", "840": "US", "528": "NL", "056": "BE", "250": "FR",
              "380": "IT", "724": "ES", "756": "CH", "442": "LU", "196": "CY", "372": "IE"}
_COUNTRY_NAMES = {"slovenská republika": "SK", "slovensko": "SK", "česká republika": "CZ"}


class RegistryError(Exception):
    """The register could not be reached or answered with an error."""


@dataclass
class Company:
    name: str
    ico: str
    street: str = ""
    zip: str = ""
    city: str = ""
    country: str = ""
    dic: str = ""
    ic_dph: str = ""
    register: str = ""

    @property
    def address(self) -> str:
        return ", ".join(x for x in (self.street, " ".join(x for x in (self.zip, self.city) if x)) if x)

    def settings(self) -> dict[str, str]:
        """The `company_*` settings this company fills in (empty values left out)."""
        values = {"company_name": self.name, "company_ico": self.ico, "company_street": self.street,
                  "company_zip": self.zip, "company_city": self.city, "company_country": self.country,
                  "company_dic": self.dic, "company_ic_dph": self.ic_dph,
                  "company_register": self.register}
        return {k: v for k, v in values.items() if v}

    def as_json(self) -> dict:
        d = asdict(self)
        d["address"] = self.address
        d["settings"] = self.settings()
        return d


# ---------------- helpers ----------------

def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def format_zip(value: str) -> str:
    digits = re.sub(r"\s", "", value or "")
    return f"{digits[:3]} {digits[3:]}" if re.fullmatch(r"\d{5}", digits) else (value or "").strip()


def street_line(street: str, reg_number, building_number, municipality: str = "") -> str:
    """'Ukážková 205/18', 'Vzorová 1'; a village without streets uses its name."""
    reg = str(reg_number or "").strip()
    reg = "" if reg in ("", "0") else reg
    bld = str(building_number or "").strip()
    number = f"{reg}/{bld}" if reg and bld else reg or bld
    base = (street or "").strip() or (municipality if number else "")
    return " ".join(x for x in (base, number) if x)


def _genitive(office: str) -> str:
    """'Mestský súd Bratislava III' → 'Mestského súdu Bratislava III' (for 'register of ...')."""
    for nom, gen in (("Mestský súd", "Mestského súdu"), ("Okresný súd", "Okresného súdu"),
                     ("Okresný úrad", "Okresného úradu")):
        if office.startswith(nom):
            return gen + office[len(nom):]
    return office


def register_entry(register: str, office: str, number: str) -> str:
    """The register line printed on invoices."""
    register, office, number = (register or "").strip(), (office or "").strip(), (number or "").strip()
    if register == "Obchodný register":
        m = re.fullmatch(r"([A-Za-z]+)/(.+)", number)
        where = f"Obchodnom registri {_genitive(office)}" if office else "Obchodnom registri"
        if m:
            return f"Zapísaná v {where}, oddiel {m.group(1)}, vložka č. {m.group(2)}"
        return f"Zapísaná v {where}" + (f", č. {number}" if number else "")
    if register == "Živnostenský register":
        where = f"Živnostenskom registri {_genitive(office)}" if office else "Živnostenskom registri"
        return f"Zapísaný v {where}" + (f", č. {number}" if number else "")
    parts = [p for p in (register, office, f"č. {number}" if number else "") if p]
    return ", ".join(parts)


_cooldown: dict[str, float] = {}  # register host → time.monotonic() until which it is not asked


def _retry_after(value: str | None) -> float | None:
    """Seconds from a Retry-After header: a number of seconds or an HTTP date."""
    value = (value or "").strip()
    if not value:
        return None
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return max(0.0, (when - datetime.datetime.now(datetime.timezone.utc)).total_seconds())


def _busy(seconds: float) -> RegistryError:
    return RegistryError(f"Register je momentálne preťažený, skús to znova o {max(1, round(seconds))} s "
                         "alebo hľadaj podľa IČO")


def _get_json(url: str, params: dict, headers: dict | None = None):
    host = urllib.parse.urlsplit(url).netloc
    left = _cooldown.get(host, 0) - time.monotonic()
    if left > 0:
        raise _busy(left)  # don't prolong the register's rate limit by asking again
    full = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(full, headers={"Accept": "application/json", "User-Agent": "fakturacia",
                                                **(headers or {})})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=tls.context()) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code != 429:
                raise RegistryError(f"Register odpovedal chybou {e.code}") from e
            wait = _retry_after(e.headers.get("Retry-After") if e.headers else None)
            if attempt == 0 and wait is not None and wait <= RETRY_MAX_WAIT:
                time.sleep(wait)
                continue
            wait = min(wait if wait is not None else COOLDOWN_DEFAULT, COOLDOWN_MAX)
            _cooldown[host] = time.monotonic() + wait
            raise _busy(wait) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise RegistryError("Register nie je dostupný") from e
        except ValueError as e:
            raise RegistryError("Register vrátil neplatnú odpoveď") from e


def _current(items: list[dict] | None) -> dict:
    """The entry still valid today (no validTo), else the most recent one."""
    items = items or []
    for it in items:
        if not it.get("validTo"):
            return it
    return max(items, key=lambda it: it.get("validFrom") or "", default={})


def _value(v) -> str:
    return (v.get("value") if isinstance(v, dict) else v) or ""


# ---------------- RPO ----------------

def rpo_company(r: dict) -> Company:
    addr = _current(r.get("addresses"))
    city = _value(addr.get("municipality"))
    country_code = str((addr.get("country") or {}).get("code") or "")
    src = r.get("sourceRegister") or {}
    reg_name = _value(src.get("value"))
    return Company(
        name=_value(_current(r.get("fullNames"))),
        ico=_value(_current(r.get("identifiers"))),
        street=street_line(addr.get("street"), addr.get("regNumber"), addr.get("buildingNumber"), city),
        zip=format_zip((addr.get("postalCodes") or [""])[0]),
        city=city,
        country=_COUNTRIES.get(country_code, ""),
        register=register_entry(reg_name, _value(_current(src.get("registrationOffices"))),
                                _value(_current(src.get("registrationNumbers")))) if reg_name else "",
    )


def _rpo_search(query: str, by_ico: bool) -> list[Company]:
    params = {"identifier": query} if by_ico else {"fullName": query, "onlyActive": "true"}
    data = _get_json(RPO_URL, params) or {}
    return [rpo_company(r) for r in data.get("results") or []]


# ---------------- Autoform ----------------

def autoform_company(r: dict) -> Company:
    city = r.get("municipality") or ""
    country = (r.get("country") or "").strip()
    return Company(
        name=r.get("name") or "",
        ico=str(r.get("cin") or ""),
        street=r.get("formatted_street") or street_line(r.get("street"), r.get("reg_number"),
                                                        r.get("building_number"), city),
        zip=format_zip(r.get("postal_code") or ""),
        city=city,
        country=_COUNTRY_NAMES.get(country.lower(), ""),
        dic=str(r.get("tin") or ""),
        ic_dph=r.get("vatin") or "",
        register=", ".join(x for x in (r.get("registration_office"), r.get("registration_number")) if x),
    )


def _autoform_search(query: str, by_ico: bool, token: str) -> list[Company]:
    params = {"q": f"{'cin' if by_ico else 'name'}:{query}", "limit": LIMIT, "filter": "active",
              "private_access_token": token}
    data = _get_json(AUTOFORM_URL, params) or []
    return [autoform_company(r) for r in data]


# ---------------- search ----------------

_cache: dict[tuple[str, str, str], tuple[float, list[Company]]] = {}


def source() -> str:
    return "autoform" if os.environ.get("FAKTURACIA_AUTOFORM_TOKEN") else "rpo"


def rank(query: str, companies: list[Company]) -> list[Company]:
    """Names starting with the query first, then names containing it as a word."""
    q = _fold(query).strip()

    def key(c: Company):
        n = _fold(c.name)
        return (0 if n.startswith(q) else 1 if re.search(rf"\b{re.escape(q)}", n) else 2, len(n), n)

    return sorted(companies, key=key)


_VAT = re.compile(r"[A-Z]{2}\d[0-9A-Z+*]{7,11}")
_VIES_ISO = {"EL": "GR"}


def _vies_search(ic_dph: str) -> list[Company]:
    r = vies.check(ic_dph)
    if r.valid is None:
        raise RegistryError(r.error or "VIES nie je dostupný")
    if not r.valid:
        return []
    country = _VIES_ISO.get(r.country, r.country)
    c = Company(name=r.name, ico="", street=r.street, zip=format_zip(r.zip) if country == "SK" else r.zip,
                city=r.city, country=country, ic_dph=r.country + r.number,
                dic=r.number if country == "SK" else "")
    if country == "SK" and c.name:
        # VIES knows no IČO: take it from the register when the name matches exactly one company
        try:
            same = [x for x in _by_name(_base_name(c.name)) if _plain(x.name) == _plain(c.name)]
        except RegistryError:
            same = []
        if len(same) == 1:
            c.ico, c.register = same[0].ico, same[0].register
    return [c]


_LEGAL_FORM = re.compile(r"[\s,]+(a\.\s?s\.|s\.\s?r\.\s?o\.|spol\.\s?s\s?r\.\s?o\.|k\.\s?s\.|v\.\s?o\.\s?s\.|"
                         r"j\.\s?s\.\s?a\.|družstvo|š\.\s?p\.)\s*$", re.I)


def _base_name(name: str) -> str:
    """'Vzor, spol. s r.o.' → 'Vzor': RPO finds nothing for the name with punctuation."""
    return _LEGAL_FORM.sub("", name).split(",")[0].strip() or name


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _fold(name))


def _by_name(query: str) -> list[Company]:
    if source() == "autoform":
        return _autoform_search(query, False, os.environ["FAKTURACIA_AUTOFORM_TOKEN"])
    return _rpo_search(query, False)


def search(query: str) -> list[Company]:
    """Companies matching a name, an IČO or an IČ DPH, best matches first."""
    query = " ".join((query or "").split())
    compact = re.sub(r"[\s.\-/]", "", query).upper()
    kind = "vat" if _VAT.fullmatch(compact) else "ico" if compact.isdigit() else "name"
    if kind == "vat":
        query = compact
    elif kind == "ico":
        if len(compact) > 8:
            return []
        query = compact.zfill(8) if len(compact) >= 6 else ""
    if len(query) < MIN_QUERY:
        return []
    src = source()
    key = (src, kind, _fold(query))
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_TTL:
        return hit[1]
    if kind == "vat":
        result = _vies_search(query)
    elif src == "autoform":
        result = _autoform_search(query, kind == "ico", os.environ["FAKTURACIA_AUTOFORM_TOKEN"])
    else:
        result = _rpo_search(query, kind == "ico")
    result = [c for c in result if c.name and (c.ico or kind == "vat")]
    if kind == "name":
        result = rank(query, result)[:LIMIT]
    if len(_cache) > 500:
        _cache.clear()
    _cache[key] = (time.monotonic(), result)
    return result
