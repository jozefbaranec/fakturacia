"""PAY by square encoder (Slovak Banking Association standard, version 1.0.0).

Payload: tab-separated fields -> CRC32 prefix -> raw LZMA1 -> 2-byte header +
2-byte length -> base32hex. The result is the text put into the QR code.
"""

from __future__ import annotations

import binascii
import lzma
from datetime import date
from decimal import Decimal

_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUV"
_FILTERS = [{"id": lzma.FILTER_LZMA1, "lc": 3, "lp": 0, "pb": 2, "dict_size": 128 * 1024}]


def _clean(s: str) -> str:
    return (s or "").replace("\t", " ").replace("\n", " ").strip()


def payload(
    *,
    amount: Decimal,
    iban: str,
    bic: str = "",
    currency: str = "EUR",
    due_date: date | None = None,
    variable_symbol: str = "",
    constant_symbol: str = "",
    specific_symbol: str = "",
    note: str = "",
) -> str:
    fields = [
        "",                                   # InvoiceID
        "1",                                  # number of payments
        "1",                                  # payment type: payment order
        f"{amount:.2f}",
        currency,
        due_date.strftime("%Y%m%d") if due_date else "",
        _clean(variable_symbol),
        _clean(constant_symbol),
        _clean(specific_symbol),
        "",                                   # originator's reference (instead of symbols)
        _clean(note)[:140],
        "1",                                  # number of bank accounts
        iban.replace(" ", "").upper(),
        bic.replace(" ", "").upper(),
        "0",                                  # standing order extension
        "0",                                  # direct debit extension
    ]
    return "\t".join(fields)


def encode(text: str) -> str:
    raw = text.encode("utf-8")
    data = binascii.crc32(raw).to_bytes(4, "little") + raw
    compressed = lzma.compress(data, format=lzma.FORMAT_RAW, filters=_FILTERS)
    blob = b"\x00\x00" + len(data).to_bytes(2, "little") + compressed
    bits = "".join(f"{b:08b}" for b in blob)
    bits += "0" * (-len(bits) % 5)
    return "".join(_ALPHABET[int(bits[i : i + 5], 2)] for i in range(0, len(bits), 5))


def decode(code: str) -> str:
    """Inverse of encode(); used by tests to verify round-trips."""
    bits = "".join(f"{_ALPHABET.index(ch):05b}" for ch in code)
    blob = bytes(int(bits[i : i + 8], 2) for i in range(0, len(bits) - len(bits) % 8, 8))
    if blob[:2] != b"\x00\x00":
        raise ValueError("Unsupported bysquare header")
    size = int.from_bytes(blob[2:4], "little")
    data = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=_FILTERS).decompress(blob[4:], size)
    crc, raw = data[:4], data[4:]
    if binascii.crc32(raw).to_bytes(4, "little") != crc:
        raise ValueError("CRC mismatch")
    return raw.decode("utf-8")
