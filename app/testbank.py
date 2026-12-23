"""Test connector with made-up payments for the first invoices of the company (development copies only)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from . import invoices
from .banks import Access, Account, Connector, Movement
from .calc import money


class TestBank(Connector):
    __test__ = False  # not a pytest class
    id = "test"
    label = "Testovacia banka (vymyslené platby)"
    bank = "Testovacia banka"
    dev_only = True

    def accounts(self, access: Access) -> list[Account]:
        return [Account("test", "SK0000000000000000000000", name="Testovací účet")]

    def movements(self, access: Access, account: Account, since: date) -> list[Movement]:
        found = [Movement("TEST-0", date.today(), Decimal("12.34"), "EUR", "Neznámy platiteľ", message="Bez faktúry")]
        rows = sorted((v for v in invoices.list_all() if v.payable > 0), key=lambda v: v.id)[:8]
        for n, inv in enumerate(rows):
            # full payment, partial payment, overpayment, missing variable symbol
            amount = [inv.payable, max(money(inv.payable / 2), Decimal("0.01")), inv.payable + 10, inv.payable][n % 4]
            found.append(Movement(
                f"TEST-{inv.id}", min(inv.issue + timedelta(days=3), date.today()), amount, inv.currency,
                inv.buyer.get("name", ""), "SK1111111111111111111111",
                "" if n % 4 == 3 else inv.variable_symbol, f"Úhrada {n + 1}"))
        return [m for m in found if m.booked_on >= since]


CONNECTOR = TestBank()
