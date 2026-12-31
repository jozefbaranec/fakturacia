"""Jinja2 environment shared by the UI and the PDF template."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from secrets import token_hex

from fastapi.templating import Jinja2Templates

from . import gmail, languages, payment_qr, travel, travel_rules, version
from .calc import UNITS, VAT_RATES, dec, fmt_money, fmt_num, fmt_price, fmt_unit_price

BASE = Path(__file__).resolve().parent

_ui = Jinja2Templates(directory=BASE / "templates")
templates = _ui.env


def _date(value) -> str:
    if not value:
        return ""
    d = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    return d.strftime("%d.%m.%Y")


templates.filters["money"] = lambda d, cur="EUR": fmt_money(dec(d), cur)
templates.filters["unit_price"] = lambda d, cur="EUR": fmt_unit_price(dec(d), cur)
templates.filters["num"] = lambda d: fmt_num(dec(d))
templates.filters["price"] = lambda d: fmt_price(dec(d))
templates.filters["d"] = _date
templates.filters["iban"] = lambda s: s if "/" in (s or "") else " ".join(
    (s or "").replace(" ", "")[i : i + 4] for i in range(0, len((s or "").replace(" ", "")), 4)
)


def _faktur(n) -> str:
    """Slovak plural: 1 faktúra, 2–4 faktúry, 0/5+ faktúr."""
    n = int(n or 0)
    return "faktúra" if n == 1 else "faktúry" if 2 <= n <= 4 else "faktúr"


templates.filters["faktur"] = _faktur


def _doklad(n) -> str:
    """Slovak plural: 1 doklad, 2–4 doklady, 0/5+ dokladov."""
    n = int(n or 0)
    return "doklad" if n == 1 else "doklady" if 2 <= n <= 4 else "dokladov"


templates.filters["doklad"] = _doklad


def _cesta(n) -> str:
    """Slovak plural: 1 cesta, 2–4 cesty, 0/5+ ciest."""
    n = int(n or 0)
    return "cesta" if n == 1 else "cesty" if 2 <= n <= 4 else "ciest"


templates.filters["cesta"] = _cesta


def initial(name: str) -> str:
    """Letter that stands for a company in its browser tab icon: „Žltý kôň“ → Ž."""
    return next((c.upper()[0] for c in name if c.isalnum()), "")


templates.filters["initial"] = initial


def _static(name: str) -> str:
    """URL of a static file with its mtime appended, so browsers drop stale copies after updates."""
    path = BASE / "static" / name
    v = int(path.stat().st_mtime) if path.exists() else 0
    return f"/static/{name}?v={v}"


templates.filters["dt"] = lambda s: datetime.fromisoformat(s).strftime("%d.%m.%Y %H:%M" if len(s) > 10 else "%d.%m.%Y")
templates.globals["payment_key"] = lambda: token_hex(16)
templates.globals["travel"] = travel
templates.globals["travel_rules"] = travel_rules
templates.globals["static"] = _static
templates.globals["app_copy"] = version.CURRENT
templates.globals["UNITS"] = list(UNITS)
templates.globals["LANGUAGES"] = languages.LANGUAGES
templates.globals["VAT_RATES"] = VAT_RATES
templates.globals["QR_FORMATS"] = payment_qr.FORMATS
templates.globals["APP_PASSWORDS_URL"] = gmail.APP_PASSWORDS_URL
templates.globals["APP_PASSWORD_SETUP_ERROR"] = gmail.APP_PASSWORD_SETUP_ERROR

ui = _ui
