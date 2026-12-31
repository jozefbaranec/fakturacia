"""Details of the trips of one month as a spreadsheet, the basis for the monthly summary (templates/travel_summary_pdf.html).
Trips have the same number on all sheets."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from . import travel, xlsx
from . import travel_rules as rules
from .calc import dec, money


def summary_rows(month: str, found: list[travel.Statement]) -> list[list]:
    rows = [["Mesiac", "Meno", "Vzťah k firme", "IBAN", "Počet ciest", "Stravné", "Vreckové", "Náhrada za km", "Palivo", "Výdavky", "Zaokrúhlenie", "Na úhradu"]]
    rows += [[travel.month_label(month), s.person["name"], travel.ROLES[s.person["role"]], s.person["iban"], len(s.shares), s.meals,
              s.pocket, money(s.basic), money(s.fuel), money(s.expenses), s.rounding, money(s.total)] for s in found]
    return rows + [["Spolu", "", "", "", "", *(sum((r[i] for r in rows[1:]), Decimal("0.00")) for i in range(5, len(rows[0])))]]


def export(month: str) -> bytes:
    trips = travel.in_month(month)
    numbers = {t.id: n for n, t in enumerate(trips, 1)}
    names = {p["id"]: p["name"] for p in travel.people()}
    shares = [["Cesta č.", "Meno", "Začiatok", "Koniec", "Odkiaľ", "Kam", "Krajina", "Účel", "Doprava", "Vozidlo", "Kilometre", "Sadzba za km",
               "Náhrada za km", "Cena paliva", "Zdroj ceny paliva", "Palivo", "Stravné", "Vreckové", "Výdavky", "Zaokrúhlenie", "Spolu", "Na kontrolu"]]
    days = [["Cesta č.", "Meno", "Dátum", "Kam", "Hodiny v SR", "Hodiny v zahraničí", "Sadzba krajiny", "Jedlo zadarmo", "Stravné v SR", "Stravné v zahraničí", "Vreckové"]]
    documents = [["Cesta č.", "Dátum", "Kam", "Druh", "Popis", "Suma", "Zaplatil", "Preplatí sa", "Súbor"]]
    for t in trips:
        for person, share in t.shares:
            drive = share.drive
            shares.append([numbers[t.id], person["name"], t.start, t.end, t.origin, t.destination, t.countries, t.purpose, t.transport_label,
                           *([t.vehicle["plate"], drive.km, drive.rate, money(drive.basic), round(drive.price, 4),
                              travel.FUEL_SOURCES[t.fuel_source], money(drive.fuel)] if drive else [""] * 7),
                           share.meals, share.pocket, money(share.expenses), share.rounding, money(share.total), " ".join(t.warnings)])
            for d in share.days:
                free = t.free_meals.get(person["id"], {}).get(d.day, ())
                days.append([numbers[t.id], person["name"], d.day, t.destination, d.hours.quantize(rules.CENT), d.hours_abroad.quantize(rules.CENT), d.country,
                             ", ".join(label for k, label in rules.MEALS.items() if k in free), money(d.meals), d.meals_abroad, d.pocket])
        for d in t.documents:
            documents.append([numbers[t.id], date.fromisoformat(d["issued_on"]), t.destination, travel.DOCUMENT_KINDS[d["kind"]].label, d["note"],
                              money(dec(d["amount"])), names[d["person_id"]] if d["person_id"] else "Firma", "áno" if t.is_refunded(d) else "nie",
                              d["filename"] if d["size"] else "chýba"])
    return xlsx.build({"Súhrn": summary_rows(month, travel.statements(month, trips)), "Cesty": shares, "Stravné": days, "Doklady": documents})
