"""Overenie IČ DPH v systéme EÚ VIES (REST API Európskej komisie)."""

from __future__ import annotations

import http.client
import json
import re
import socket
from dataclasses import asdict, dataclass

from . import tls

HOST = "ec.europa.eu"
PATH = "/taxation_customs/vies/rest-api/check-vat-number"
TIMEOUT = 15  # celá odpoveď (registre krajín bývajú pomalé)
CONNECT_TIMEOUT = 4  # jedna adresa; nefunkčná IPv6 trasa nesmie blokovať desiatky sekúnd

# VIES používa pre Grécko kód EL, nie ISO GR
_COUNTRY_ALIASES = {"GR": "EL"}

_ERRORS = {
    "INVALID_INPUT": "Neplatný formát IČ DPH",
    "MS_UNAVAILABLE": "Register tejto krajiny je momentálne nedostupný, skús to neskôr",
    "MS_MAX_CONCURRENT_REQ": "Register tejto krajiny je preťažený, skús to neskôr",
    "SERVICE_UNAVAILABLE": "Služba VIES je momentálne nedostupná, skús to neskôr",
    "TIMEOUT": "Register tejto krajiny neodpovedal včas, skús to neskôr",
    "GLOBAL_MAX_CONCURRENT_REQ": "Služba VIES je preťažená, skús to neskôr",
}


@dataclass
class Check:
    valid: bool | None  # None = overenie sa nepodarilo
    country: str = ""
    number: str = ""
    name: str = ""
    address: str = ""
    street: str = ""
    zip: str = ""
    city: str = ""
    checked_at: str = ""
    error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def split(ic_dph: str) -> tuple[str, str]:
    """'SK 2020 123 456' → ('SK', '2020123456'). Bez platného prefixu krajiny ValueError."""
    s = re.sub(r"[\s.\-/]", "", ic_dph or "").upper()
    if not re.fullmatch(r"[A-Z]{2}[0-9A-Z+*]{2,12}", s):
        raise ValueError("IČ DPH musí začínať kódom krajiny, napr. SK2020123456")
    country, number = s[:2], s[2:]
    return _COUNTRY_ALIASES.get(country, country), number


def _clean(v) -> str:
    v = (v or "").strip()
    return "" if v == "---" else v


def parse_address(address: str) -> tuple[str, str, str]:
    """Adresa z VIES je viacriadkový text ('Ukážková 28\\n90001 Bratislava\\nSlovensko').
    Vráti (ulica, PSČ, mesto); keď riadok s PSČ nenájde, celé ostane v ulici."""
    lines = [ln.strip() for ln in address.splitlines() if ln.strip()]
    for i, ln in enumerate(lines):
        m = re.fullmatch(r"(?:[A-Z]{1,2}-)?(\d[\d ]{2,8}\d)\s+(.+)", ln)
        if m and i > 0:
            return ", ".join(lines[:i]), m.group(1).replace(" ", ""), m.group(2)
    return ", ".join(lines), "", ""


def _connect(address, timeout=None, source_address=None, *args, **kwargs) -> socket.socket:
    """Ako socket.create_connection, ale IPv4 skôr a s krátkym timeoutom na každú adresu."""
    host, port = address
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    infos.sort(key=lambda i: i[0] != socket.AF_INET)
    err: OSError = OSError(f"{host} sa nepodarilo nájsť")
    for family, type_, proto, _, addr in infos:
        sock = socket.socket(family, type_, proto)
        try:
            sock.settimeout(CONNECT_TIMEOUT)
            sock.connect(addr)
            sock.settimeout(timeout)
            return sock
        except OSError as e:
            err = e
            sock.close()
    raise err


def _post(payload: dict) -> dict:
    conn = http.client.HTTPSConnection(HOST, timeout=TIMEOUT, context=tls.context())
    conn._create_connection = _connect
    try:
        conn.request("POST", PATH, json.dumps(payload),
                     {"Content-Type": "application/json", "Accept": "application/json"})
        return json.loads(conn.getresponse().read())
    finally:
        conn.close()


def check(ic_dph: str) -> Check:
    try:
        country, number = split(ic_dph)
    except ValueError as e:
        return Check(valid=None, error=str(e))
    try:
        data = _post({"countryCode": country, "vatNumber": number})
    except (OSError, http.client.HTTPException, ValueError) as e:
        return Check(valid=None, country=country, number=number,
                     error=f"Nepodarilo sa spojiť so službou VIES ({e or type(e).__name__})")
    if data.get("actionSucceed") is False or "valid" not in data:
        codes = [w.get("error", "") for w in data.get("errorWrappers") or []]
        msg = next((_ERRORS[c] for c in codes if c in _ERRORS), None)
        return Check(valid=None, country=country, number=number,
                     error=msg or f"VIES vrátil chybu: {', '.join(codes) or 'neznáma'}")
    address = _clean(data.get("address"))
    street, zip_, city = parse_address(address) if address else ("", "", "")
    return Check(
        valid=bool(data["valid"]), country=country, number=number,
        name=_clean(data.get("name")), address=address,
        street=street, zip=zip_, city=city,
        checked_at=(data.get("requestDate") or "")[:10],
    )
