"""Reminder of the turnover limit in LICENSE. It never blocks anything and sends nothing."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from . import feedback, updates
from .invoices import InvoiceView

LIMIT = Decimal("200000")  # EUR a year without VAT, the same as in LICENSE


@dataclass(frozen=True)
class Notice:
    year: int
    repeated: bool  # the invoices were over the limit in the year before too
    limit: Decimal = LIMIT
    terms_url: str = f"{updates.PROJECT_URL}#licencia"

    @property
    def deadline(self) -> date:
        """Free use ends six months after the first period over the limit, here a calendar year."""
        return date(self.year + 1, 6, 30)

    @property
    def mailto(self) -> str:
        return feedback.mailto("Licencia na Fakturáciu", "Dobrý deň,\n\nmám záujem o licenciu pre firmu ")


def _over_limit(issued: Iterable[InvoiceView]) -> bool:
    return sum((inv.totals.net for inv in issued if inv.currency == "EUR"), Decimal(0)) > LIMIT


def notice(by_year: Mapping[str, Iterable[InvoiceView]], year: int) -> Notice | None:
    """Only the user knows the whole turnover; invoices in other currencies are left out."""
    if not _over_limit(by_year.get(f"{year:04d}", [])):
        return None
    return Notice(year, repeated=_over_limit(by_year.get(f"{year - 1:04d}", [])))
