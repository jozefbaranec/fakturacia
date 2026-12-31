"""Logbook of company cars. Every ride from A to B has its own row, as § 85n of the VAT act asks for when the whole VAT
of a car is deducted. Only business rides are kept here; kilometres between them are shown, not treated as a mistake."""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal

from . import db, travel, xlsx
from .calc import dec, parse_amount
from .invoices import _iso_date

COMPANY_CAR = "company_car"
KINDS = {"fuel": "Tankovanie, nabíjanie", "parking": "Parkovanie, mýto, známka", "service": "Servis, oprava, pneumatiky",
         "other": "Iný náklad na vozidlo"}
MAX_KM = 2_000_000


# ---------- cars ----------

def cars() -> list[dict]:
    """km: the last known state of the odometer."""
    return travel.rows("SELECT c.*, COALESCE((SELECT km_end FROM travel_rides r WHERE r.car_id = c.id ORDER BY starts_at DESC, id DESC "
                       "LIMIT 1), started_km) AS km FROM travel_cars c ORDER BY c.archived, c.name COLLATE NOCASE")


def car(car_id) -> dict:
    if found := next((c for c in cars() if str(c["id"]) == str(car_id)), None):
        return found
    raise ValueError("Služobné vozidlo: vyber jednu z možností.")


def _odometer(form, key: str, label: str) -> int:
    if not travel._text(form, key):
        raise ValueError(f"{label}: zadaj číslo z tachometra.")
    try:
        km = dec(form.get(key))
    except ValueError as e:
        raise ValueError(f"{label}: zadaj číslo z tachometra.") from e
    if km != km.to_integral_value() or not 0 <= km <= MAX_KM:
        raise ValueError(f"{label}: zadaj celé kilometre z tachometra.")
    return int(km)


def save_car(car_id: int | None, form) -> int:
    vin = re.sub(r"\s", "", form.get("vin") or "").upper()
    if vin and not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", vin):
        raise ValueError("VIN má 17 znakov, bez písmen I, O a Q.")
    return travel.write("travel_cars", car_id, {
        "name": travel._required(form, "name", "Vozidlo"), "plate": travel._required(form, "plate", "EČV").upper(), "vin": vin,
        "started_on": _iso_date(form.get("started_on"), "začiatku evidencie"),
        "started_km": _odometer(form, "started_km", "Tachometer na začiatku evidencie"), "archived": int(form.get("archived") == "1")})


def delete_car(car_id: int) -> None:
    travel.remove("travel_cars", car_id, "Vozidlo má jazdy alebo doklady, môžeš ho iba archivovať.")


# ---------- rides ----------

def _ride_values(form) -> dict:
    start, end = travel._moment(form, "starts_at", "Začiatok jazdy"), travel._moment(form, "ends_at", "Koniec jazdy")
    if start >= end:
        raise ValueError("Koniec jazdy musí byť po jej začiatku.")
    if (end - start).days >= 2:
        raise ValueError("Jedna jazda je z miesta A do miesta B. Dlhšiu cestu rozdeľ na viac jázd.")
    travel.check_open(start.isoformat()[:7])
    first, last = _odometer(form, "km_start", "Tachometer pred jazdou"), _odometer(form, "km_end", "Tachometer po jazde")
    if last <= first:
        raise ValueError("Tachometer po jazde musí byť vyšší ako pred ňou.")
    return {"car_id": car(form.get("car_id"))["id"], "driver_id": int(travel._choice(form, "driver_id", {str(p["id"]) for p in travel.people()}, "Vodič")),
            "starts_at": start.isoformat(timespec="minutes"), "ends_at": end.isoformat(timespec="minutes"),
            "origin": travel._required(form, "origin", "Odkiaľ"), "destination": travel._required(form, "destination", "Kam"),
            "purpose": travel._required(form, "purpose", "Účel jazdy"), "km_start": first, "km_end": last}


def ride(ride_id: int) -> dict | None:
    return next(iter(travel.rows("SELECT * FROM travel_rides WHERE id = ?", (ride_id,))), None)


@db.atomic()
def save_ride(ride_id: int | None, form) -> dict:
    values = _ride_values(form)
    if ride_id is not None:
        old = ride(ride_id)
        if not old:
            raise ValueError("Jazda neexistuje.")
        travel.check_open(old["starts_at"][:7])
    travel.write("travel_rides", ride_id, values)
    return values


@db.atomic()
def delete_ride(ride_id: int) -> None:
    if old := ride(ride_id):
        travel.check_open(old["starts_at"][:7])
        travel.remove("travel_rides", ride_id, "")


def _trip_ride_values(trip: travel.Trip, form) -> list[dict]:
    """There and back as two rides. Without the way back only the first one, the others are added in the logbook."""
    travel.check_open(trip.month)
    if trip.transport != COMPANY_CAR or form.get("driver_id") not in {str(p["id"]) for p in trip.crew}:
        raise ValueError("Vyber vodiča z posádky cesty služobným vozidlom.")
    if trip_rides(trip.id):
        raise ValueError("Cesta už má jazdy v knihe jázd.")
    same = {"car_id": form.get("car_id"), "driver_id": form.get("driver_id"), "purpose": trip.purpose}
    rides = [_ride_values(same | {"starts_at": trip.starts_at, "ends_at": form.get("arrived_at"), "origin": trip.origin,
                                  "destination": trip.destination, "km_start": form.get("km_start"), "km_end": form.get("km_there")})]
    if form.get("left_at") or form.get("km_end"):
        rides.append(_ride_values(same | {"starts_at": form.get("left_at"), "ends_at": trip.ends_at, "origin": trip.destination,
                                          "destination": trip.origin, "km_start": form.get("km_there"), "km_end": form.get("km_end")}))
        if rides[1]["starts_at"] < rides[0]["ends_at"]:
            raise ValueError("Odchod späť musí byť po príchode do cieľa.")
    if rides[-1]["ends_at"] > trip.ends_at:
        raise ValueError("Jazda sa musí skončiť najneskôr s cestou.")
    return [values | {"trip_id": trip.id} for values in rides]


def _insert_rides(found: list[dict]) -> None:
    with db.tx() as c:
        for values in found:
            travel.insert(c, "travel_rides", values)


@db.atomic()
def add_trip_rides(trip: travel.Trip, form) -> None:
    _insert_rides(_trip_ride_values(travel._current_trip(trip), form))


def trips_without_rides(name: str) -> list[travel.Trip]:
    """Finished trips of the month by a company car that are not in the logbook. A trip does not know its car."""
    known = {r["trip_id"] for r in travel.rows("SELECT DISTINCT trip_id FROM travel_rides WHERE trip_id IS NOT NULL")}
    now = datetime.now().isoformat(timespec="minutes")
    return [t for t in travel.in_month(name) if t.transport == COMPANY_CAR and t.id not in known and t.ends_at <= now]


# columns of the table in which many trips are filled in at once
BULK = ("km_start", "arrived", "km_there", "left", "km_end")


@db.atomic()
def add_many(car_id: int, name: str, form) -> int:
    """Fields are named <column>_<trip>, times are on the first and the last day of the trip. Rows without
    the odometer are left for later, the page can fill the times into all of them. Nothing is saved when one of the others is wrong."""
    found, count = [], 0
    for trip in trips_without_rides(name):
        row = {k: travel._text(form, f"{k}_{trip.id}") for k in (*BULK, "driver_id")}
        if not any(row[k] for k in ("km_start", "km_there", "km_end")):
            continue
        values = row | {"car_id": str(car_id), "arrived_at": f"{trip.starts_at[:10]}T{row['arrived']}" if row["arrived"] else "",
                        "left_at": f"{trip.ends_at[:10]}T{row['left']}" if row["left"] else ""}
        try:
            found += _trip_ride_values(trip, values)
        except ValueError as e:
            raise ValueError(f"{trip.destination} {trip.start:%d.%m.%Y}: {e}") from e
        count += 1
    if not count:
        raise ValueError("Vyplň aspoň jednu cestu.")
    _insert_rides(found)
    return count


def rides(car_id: int) -> list[dict]:
    """All rides of the car in order. number: within the year. outside: kilometres before the ride that are not in the logbook."""
    found = travel.rows("SELECT r.*, p.name AS driver, t.starts_at AS trip_start, t.ends_at AS trip_end, t.destination AS trip, "
                        "(SELECT count(*) FROM travel_crew w WHERE w.trip_id = r.trip_id AND w.person_id = r.driver_id) AS in_crew "
                        "FROM travel_rides r JOIN travel_people p ON p.id = r.driver_id LEFT JOIN travel_trips t ON t.id = r.trip_id "
                        "WHERE r.car_id = ? ORDER BY r.starts_at, r.id", (car_id,))
    numbers = Counter()
    km, until, start = car(car_id)["started_km"], "", car(car_id)["started_on"]
    for r in found:
        numbers[r["starts_at"][:4]] += 1
        warnings = []
        if r["starts_at"][:10] < start:
            warnings.append("Jazda je pred začiatkom evidencie vozidla.")
        if r["km_start"] < km:
            warnings.append(f"Tachometer pred jazdou je nižší ako predchádzajúci stav {km} km.")
        if r["starts_at"] < until:
            warnings.append("Časovo sa prekrýva s inou jazdou.")
        if r["trip_start"] and not r["trip_start"] <= r["starts_at"] < r["ends_at"] <= r["trip_end"]:
            warnings.append("Jazda nie je v čase cesty.")
        if r["trip_id"] and not r["in_crew"]:
            warnings.append("Vodič nie je v posádke cesty.")
        r |= {"number": numbers[r["starts_at"][:4]], "km": r["km_end"] - r["km_start"], "outside": max(0, r["km_start"] - km), "warnings": warnings}
        km, until = r["km_end"], max(until, r["ends_at"])
    return found


def trip_rides(trip_id: int) -> list[dict]:
    return travel.rows("SELECT r.*, r.km_end - r.km_start AS km, p.name AS driver, c.name AS car, c.plate FROM travel_rides r "
                       "JOIN travel_people p ON p.id = r.driver_id JOIN travel_cars c ON c.id = r.car_id WHERE r.trip_id = ? "
                       "ORDER BY r.starts_at, r.id", (trip_id,))


# ---------- what was bought for the car ----------

def cost_values(form, stored: dict) -> dict:
    """stored: columns of the file, empty without one"""
    kind = travel._choice(form, "kind", KINDS, "Druh nákladu")
    bought_on = _iso_date(form.get("issued_on"), "dokladu")
    travel.check_open(bought_on[:7])
    if not travel._text(form, "amount"):
        raise ValueError("Suma: vyplň sumu z dokladu.")
    amount = parse_amount(form.get("amount"), "Suma")
    return {"car_id": car(form.get("car_id"))["id"], "kind": kind, "bought_on": bought_on, "amount": str(amount),
            **travel.car_values(form, kind, amount), "note": travel._text(form, "note")} | stored


@db.atomic()
def add_cost(form, file: tuple[str, bytes] = ("", b"")) -> None:
    values = cost_values(form, travel.file_values(*file))
    if values.get("sha256") and travel.rows("SELECT 1 FROM travel_car_costs WHERE sha256 = ?", (values["sha256"],)):
        raise ValueError("Tento doklad je už pri vozidle uložený.")
    travel.write("travel_car_costs", None, values)


@db.atomic()
def delete_cost(cost_id: int) -> None:
    for r in travel.rows("SELECT bought_on FROM travel_car_costs WHERE id = ?", (cost_id,)):
        travel.check_open(r["bought_on"][:7])
    travel.remove("travel_car_costs", cost_id, "")


def cost_file(cost_id: int) -> dict | None:
    return next(iter(travel.rows("SELECT filename, mime, data FROM travel_car_costs WHERE id = ? AND length(data) > 0", (cost_id,))), None)


def costs(car_id: int, period: str) -> list[dict]:
    """period: 2026 or 2026-12. Also documents of trips that belong to the car."""
    return travel.rows(
        "SELECT id, NULL AS trip_id, kind, bought_on, amount, net, quantity, note, filename, length(data) AS size FROM travel_car_costs "
        "WHERE car_id = :car AND bought_on LIKE :period UNION ALL "
        "SELECT id, trip_id, kind, issued_on, amount, net, quantity, note, filename, length(data) FROM travel_documents "
        "WHERE car_id = :car AND issued_on LIKE :period ORDER BY bought_on, id", {"car": car_id, "period": f"{period}-%"})


def cost_label(cost: dict) -> str:
    return KINDS.get(cost["kind"]) or travel.DOCUMENT_KINDS[cost["kind"]].label


# ---------- a month and the export ----------

def month(car_id: int, name: str) -> dict:
    everything = rides(car_id)
    mine = [r for r in everything if r["starts_at"][:7] == name]
    bought = costs(car_id, name)
    return {"rides": mine, "costs": bought, "km": sum(r["km"] for r in mine), "outside": sum(r["outside"] for r in mine),
            "odometer": _odometer_after(car(car_id), everything, name), "to_check": sum(bool(r["warnings"]) for r in mine),
            "quantity": sum((dec(c["quantity"]) for c in bought if c["quantity"]), Decimal(0))}


def _odometer_after(found: dict, everything: list[dict], name: str) -> int:
    return next((r["km_end"] for r in reversed(everything) if r["starts_at"][:7] <= name), found["started_km"])


def export(car_id: int, year: str, company: dict[str, str]) -> bytes:
    """A spreadsheet the tax office can process."""
    found, everything = car(car_id), rides(car_id)
    first = max(f"{year}-01", found["started_on"][:7])
    last = min(f"{year}-12", date.today().isoformat()[:7])
    months = [m for m in (f"{year}-{n:02}" for n in range(1, 13)) if first <= m <= last]
    about = [["Kniha jázd", int(year)], ["Firma", company["company_name"]], ["IČO", company["company_ico"]],
             ["Názov a typ vozidla", found["name"]], ["EČV", found["plate"]], ["VIN", found["vin"]],
             ["Začiatok evidencie", date.fromisoformat(found["started_on"])], ["Tachometer na začiatku evidencie", found["started_km"]], [],
             ["Mesiac", "Tachometer po poslednej jazde"], *([travel.month_label(m), _odometer_after(found, everything, m)] for m in months)]
    table = [["Číslo", "Vodič", "Začiatok", "Koniec", "Odkiaľ", "Kam", "Účel", "Tachometer pred", "Tachometer po", "Kilometre",
              "Kilometre mimo evidencie pred jazdou"]]
    table += [[r["number"], r["driver"], datetime.fromisoformat(r["starts_at"]), datetime.fromisoformat(r["ends_at"]), r["origin"],
               r["destination"], r["purpose"], r["km_start"], r["km_end"], r["km"], r["outside"]] for r in everything if r["starts_at"][:4] == year]
    bought = [["Dátum", "Druh", "Popis", "Množstvo", "Cena bez DPH", "Cena s DPH", "Súbor"]]
    bought += [[date.fromisoformat(c["bought_on"]), cost_label(c), c["note"], dec(c["quantity"]) if c["quantity"] else "",
                dec(c["net"]) if c["net"] else "", dec(c["amount"]), c["filename"]] for c in costs(car_id, year)]
    return xlsx.build({"Vozidlo": about, "Jazdy": table, "Nákupy": bought})
