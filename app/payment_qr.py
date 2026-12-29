"""QR code on an issued invoice: which format the buyer's bank can read, and the European EPC QR.

PAY by square (app/paybysquare.py) is read by Slovak banks only. Banks elsewhere in the euro area
use the code of EPC069-12, in Austria "Zahlen mit Code" and in Germany GiroCode.
"""

from __future__ import annotations

import re
from decimal import Decimal

from . import vat

BY_SQUARE = "by_square"
EPC = "epc"
NONE = "none"

FORMATS = {
    BY_SQUARE: "PAY by square (slovenské banky)",
    EPC: "Európsky EPC QR (zahraničné banky, iba EUR)",
    NONE: "Žiadny",
}
AUTOMATIC = ""  # of a partner: by the country

_MAX_BYTES = 331  # EPC069-12: version 13 of the QR code with error correction M


def suggest(partner, currency: str = "EUR") -> str:
    """The format chosen for the partner, or the one by its country."""
    if partner["qr_code"] in FORMATS:
        chosen = partner["qr_code"]
    else:
        chosen = BY_SQUARE if vat.iso_country(partner["country"]) == "SK" else EPC
    return BY_SQUARE if chosen == EPC and currency != "EUR" else chosen


def check(qr_code: str, currency: str) -> str:
    if qr_code not in FORMATS:
        raise ValueError("Neznámy formát QR kódu.")
    if qr_code == EPC and currency != "EUR":
        raise ValueError("Európsky QR kód sa dá použiť iba na faktúre v eurách.")
    return qr_code


def _clean(text: str) -> str:
    return " ".join((text or "").split())


def epc_payload(*, name: str, iban: str, amount: Decimal, bic: str = "", variable_symbol: str = "",
                number: str = "") -> str | None:
    """Text of the EPC QR code, version 002; None when the format cannot hold the payment.

    The format has no variable symbol. The message starts with it in the form that
    app/statement.py and app/bank_payments.py recognize when the payment arrives."""
    name = _clean(name)[:70]
    if not name or not Decimal("0.01") <= amount <= Decimal("999999999.99"):
        return None
    bic = re.sub(r"\s", "", bic or "").upper()
    if not re.fullmatch(r"[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?", bic):
        bic = ""  # optional within the EEA; a wrong one would spoil the whole code
    symbol = f"VS{variable_symbol} " if variable_symbol else ""
    head = "\n".join([
        "BCD", "002", "1", "SCT",  # 1: UTF-8, SCT: SEPA credit transfer
        bic, name, re.sub(r"\s", "", iban).upper(), f"EUR{amount:.2f}",
        "",                        # purpose
        "",                        # structured reference (ISO 11649), excludes the message
        "",
    ])
    message = f"{symbol}Faktura {_clean(number)}"[:140]
    room = _MAX_BYTES - len(head.encode())
    return head + message.encode()[:room].decode(errors="ignore").rstrip()
