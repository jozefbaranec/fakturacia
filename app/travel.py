"""Business trips: people, private vehicles, trips with documents, conflicts and the monthly statement.

The amounts are never stored, they follow from the trip and app/travel_rules.py. A closed month refuses
changes, so a paid statement stays as it was. A trip belongs to the month in which it ended."""

from __future__ import annotations

import io
import json
import re
import sqlite3
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import cached_property
from hashlib import sha256

from PIL import Image, ImageOps, UnidentifiedImageError
from starlette.datastructures import FormData

from . import db, journal, places
from . import travel_rules as rules
from .calc import dec, parse_amount
from .country_rates import COUNTRIES
from .invoices import _iso_date
from .travel_rules import ZERO

ROLES = {"employee": "Zamestnanec", "director": "Konateľ alebo člen orgánu bez pracovnej zmluvy"}
PRIVATE_CAR = "private_car"
TRANSPORT = {
    "plane": "Lietadlo", "train": "Vlak", "bus": "Autobus", PRIVATE_CAR: "Súkromné vozidlo",
    "company_car": "Služobné vozidlo", "other": "Iné",
}
FUEL_SOURCES = {"receipt": "Doklad o tankovaní", "statistics": "Štatistický úrad SR (cena v čase nástupu na cestu)"}


@dataclass(frozen=True)
class DocumentKind:
    label: str
    paid: bool = True     # returned to the person who paid it
    on_trip: bool = True  # its date has to fall into the trip


FUEL, PROOF = "fuel", "proof"
DOCUMENT_KINDS = {
    "ticket": DocumentKind("Cestovný lístok, letenka", on_trip=False),
    "accommodation": DocumentKind("Ubytovanie", on_trip=False),
    "parking": DocumentKind("Parkovanie, mýto"),
    FUEL: DocumentKind("Tankovanie, nabíjanie"),
    "other": DocumentKind("Iný nutný výdavok", on_trip=False),
    PROOF: DocumentKind("Iba dôkaz o ceste (káva, potraviny)", paid=False),
}
MAX_BYTES = 5_000_000   # of a PDF
MAX_PHOTO = 25_000_000  # before it is made smaller
PHOTO_SIZE = 2000       # px of the longer side, enough to read a receipt
REFUEL_DAYS = 31        # further from the trip, the receipt hardly belongs to it


# ---------- people and vehicles ----------

def rows(sql: str, args=()) -> list[dict]:
    with db.tx() as c:
        return [dict(r) for r in c.execute(sql, args)]


def insert(c: sqlite3.Connection, table: str, values: dict) -> int:
    return c.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                     list(values.values())).lastrowid


def write(table: str, row_id: int | None, values: dict) -> int:
    with db.tx() as c:
        if row_id is None:
            return insert(c, table, values)
        if not c.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ?", [*values.values(), row_id]).rowcount:
            raise ValueError("Záznam už neexistuje. Obnov stránku.")  # deleted in another window
        return row_id


def _choice(form, key: str, options, label: str) -> str:
    value = form.get(key) or ""
    if value not in options:
        raise ValueError(f"{label}: vyber jednu z možností.")
    return value


def _text(form, key: str) -> str:
    return " ".join((form.get(key) or "").split())


def _required(form, key: str, label: str) -> str:
    if not (value := _text(form, key)):
        raise ValueError(f"{label}: vyplň údaj.")
    return value


def _positive(value: str, label: str, limit: int) -> Decimal:
    try:
        number = dec(value)
    except ValueError as e:
        raise ValueError(f"{label}: zadaj platné číslo.") from e
    if not 0 < number <= limit:
        raise ValueError(f"{label}: zadaj číslo väčšie ako 0, najviac {limit}.")
    return number


def people() -> list[dict]:
    return rows("SELECT * FROM travel_people ORDER BY archived, name COLLATE NOCASE")


def save_person(person_id: int | None, form) -> int:
    return write("travel_people", person_id, {
        "name": _required(form, "name", "Meno"), "role": _choice(form, "role", ROLES, "Vzťah k firme"),
        "address": _text(form, "address"), "iban": _text(form, "iban"), "archived": int(form.get("archived") == "1")})


def vehicles() -> list[dict]:
    return rows("SELECT v.*, p.name AS person FROM travel_vehicles v JOIN travel_people p ON p.id = v.person_id "
                 "ORDER BY v.archived, v.name COLLATE NOCASE")


def save_vehicle(vehicle_id: int | None, form) -> int:
    norm = _choice(form, "norm", rules.NORMS, "Údaj o spotrebe")
    fuel = _choice(form, "fuel", rules.FUELS, "Palivo")
    if (norm == "electric") != (fuel == "electricity") and norm != "agreed":
        raise ValueError("Údaj o spotrebe nezodpovedá palivu. Pre elektrinu vyber Elektromobil.")
    if fuel in ("lpg", "cng") and norm != "agreed":
        raise ValueError("Pri plyne sa náhrada dohaduje osobitne (§ 7 ods. 7). Ako údaj o spotrebe vyber dohodnutú.")
    person = _choice(form, "person_id", {str(p["id"]) for p in people()}, "Majiteľ")
    return write("travel_vehicles", vehicle_id, {
        "person_id": int(person), "name": _required(form, "name", "Vozidlo"),
        "plate": _required(form, "plate", "EČV").upper(), "kind": _choice(form, "kind", rules.VEHICLE_KINDS, "Druh"),
        "fuel": fuel, "norm": norm, "consumption": str(_positive(form.get("consumption"), "Spotreba", 100)),
        "consumption_special": str(_positive(form.get("consumption_special"), "Spotreba v meste", 100))
        if rules.NORMS[norm].own_figure else "",
        "agreed_on": _iso_date(form["agreed_on"], "dohody") if form.get("agreed_on") else "",
        "archived": int(form.get("archived") == "1")})


def remove(table: str, row_id: int, used: str) -> None:
    try:
        with db.tx() as c:
            c.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
    except sqlite3.IntegrityError as e:
        raise ValueError(used) from e


def delete_person(person_id: int) -> None:
    remove("travel_people", person_id, "Osoba má cesty, jazdy alebo vozidlo, môžeš ju iba archivovať.")


def delete_vehicle(vehicle_id: int) -> None:
    remove("travel_vehicles", vehicle_id, "Vozidlo má cesty alebo tankovania, môžeš ho iba archivovať.")


# ---------- frequent routes ----------

ROUTE_TIMES = {"leaves_at": "Odchod", "returns_at": "Návrat", "border_out": "Odchod zo SR", "border_back": "Návrat do SR"}
PRIORITIES = {1: "Vysoká", 2: "Bežná", 3: "Nízka"}


def routes() -> list[dict]:
    """The preferred first, then those with the most trips."""
    return rows("SELECT r.*, v.name AS vehicle, v.plate, v.person_id, COALESCE(v.archived, 0) AS vehicle_archived, "
                "(SELECT count(*) FROM travel_trips t WHERE t.origin = r.origin COLLATE NOCASE "
                "AND t.destination = r.destination COLLATE NOCASE) AS trips "
                "FROM travel_routes r LEFT JOIN travel_vehicles v ON v.id = r.vehicle_id "
                "ORDER BY r.priority, trips DESC, r.destination COLLATE NOCASE, r.id")


def save_route(route_id: int | None, form) -> int:
    vehicle = None
    if form.get("vehicle_id"):
        chosen = _choice(form, "vehicle_id", {str(v["id"]) for v in vehicles()}, "Vozidlo")
        vehicle = next(v for v in vehicles() if str(v["id"]) == chosen)
    km = whole_km(form, "km", "Kilometre") if _text(form, "km") else 0
    special = whole_km(form, "special_km", "Z toho v meste alebo po diaľnici") if _text(form, "special_km") else 0
    if special > km:
        raise ValueError("Kilometrov v meste alebo po diaľnici nemôže byť viac ako všetkých.")
    return write("travel_routes", route_id, {
        "priority": int(_choice(form, "priority", {str(p) for p in PRIORITIES}, "Priorita")),
        "origin": _required(form, "origin", "Odkiaľ"), "destination": _required(form, "destination", "Kam"),
        "purpose": _text(form, "purpose"), "vehicle_id": vehicle["id"] if vehicle else None, "km": km,
        "special_km": special if vehicle and rules.NORMS[vehicle["norm"]].special else 0,
        "country": _text(form, "country"), **_route_times(form)})


def _route_times(form) -> dict:
    found = {}
    for key, label in ROUTE_TIMES.items():
        value = _text(form, key)
        if value and key.startswith("border") and not _text(form, "country"):
            raise ValueError("Krajina: pri čase prechodu hranice vyber krajinu cieľa.")
        try:
            found[key] = time.fromisoformat(value).isoformat("minutes") if value else ""
        except ValueError as e:
            raise ValueError(f"{label}: zadaj čas.") from e
    return found


def route_of(trip: Trip) -> dict | None:
    """The frequent route the trip would be saved as, None when it is already there."""
    row = {k: trip.row[k] for k in ("origin", "destination", "vehicle_id", "km", "special_km", "country")}
    if any(all(r[k] == v for k, v in row.items()) for r in routes()):
        return None
    times = {"leaves_at": trip.starts_at[11:], "returns_at": trip.ends_at[11:], "border_out": "", "border_back": ""}
    if len(trip.stays) == 1 and trip.stays[0]["entered"][:10] == trip.starts_at[:10] and trip.abroad_to[:10] == trip.ends_at[:10]:
        times |= {"border_out": trip.stays[0]["entered"][11:], "border_back": trip.abroad_to[11:]}
    return row | times | {"purpose": trip.row["purpose"], "priority": 2}


def add_route(trip: Trip) -> None:
    if route := route_of(trip):
        write("travel_routes", None, route)


def delete_route(route_id: int) -> None:
    remove("travel_routes", route_id, "Trasu sa nepodarilo zmazať.")


# ---------- refuelling of private vehicles ----------

_REFUEL_SELECT = ("SELECT r.id, r.vehicle_id, r.fueled_on, r.price, r.quantity, r.filename, length(r.data) AS size, "
                  "v.name AS vehicle, v.plate, v.fuel FROM travel_refuels r JOIN travel_vehicles v ON v.id = r.vehicle_id ")


def refuels() -> list[dict]:
    """The newest first, with the trips they are used for."""
    found = rows(_REFUEL_SELECT + "ORDER BY r.fueled_on DESC, r.id DESC")
    trips = {}
    for t in rows("SELECT l.refuel_id, t.id, t.destination, t.starts_at FROM travel_trip_refuels l "
                   "JOIN travel_trips t ON t.id = l.trip_id ORDER BY t.starts_at"):
        trips.setdefault(t["refuel_id"], []).append(t)
    return [r | {"trips": trips.get(r["id"], [])} for r in found]


def _has_refuel(form, file: tuple[str, bytes]) -> bool:
    return bool(file[1]) or any(_text(form, k) for k in ("refuel_on", "refuel_price", "refuel_quantity"))


def refuel_values(form, vehicle_id: int, stored: dict) -> dict:
    """stored: columns of the file from file_values, empty without one"""
    values = {"vehicle_id": vehicle_id, "fueled_on": _iso_date(form.get("refuel_on"), "tankovania"),
              "price": str(_positive(form.get("refuel_price"), "Cena za jednotku", 100)),
              "quantity": str(_positive(form.get("refuel_quantity"), "Natankované množstvo", 10000))}
    if stored:
        values |= stored
        if known := rows("SELECT fueled_on FROM travel_refuels WHERE sha256 = ?", (values["sha256"],)):
            raise ValueError(f"Tento doklad je už uložený ako tankovanie z {date.fromisoformat(known[0]['fueled_on']):%d.%m.%Y}. "
                             "Vyber ho zo zoznamu.")
    return values


def add_refuel(form, file: tuple[str, bytes] = ("", b"")) -> None:
    vehicle = _choice(form, "vehicle_id", {str(v["id"]) for v in vehicles()}, "Vozidlo")
    write("travel_refuels", None, refuel_values(form, int(vehicle), file_values(*file)))


def use_refuel(trip_id: int, refuel_id: int) -> None:
    """The price of the fuel on the trip is from this refuelling."""
    with db.tx() as c:
        c.execute("INSERT INTO travel_trip_refuels (trip_id, refuel_id) VALUES (?, ?)", (trip_id, refuel_id))
        c.execute("UPDATE travel_trips SET fuel_source = 'receipt', fuel_prices = (SELECT price FROM travel_refuels WHERE id = ?) WHERE id = ?",
                  (refuel_id, trip_id))


def delete_refuel(refuel_id: int) -> None:
    remove("travel_refuels", refuel_id, "Tankovanie je použité na cestách. Najprv ho z nich odober.")


def refuel_file(refuel_id: int) -> dict | None:
    return next(iter(rows("SELECT filename, mime, data FROM travel_refuels WHERE id = ? AND length(data) > 0", (refuel_id,))), None)


# ---------- rates ----------

def rates() -> list[rules.Rates]:
    """Published ones and those added by the user, who can replace a published one with the same day."""
    own = [rules.Rates(r["valid_from"], (dec(r["meals_5"]), dec(r["meals_12"]), dec(r["meals_18"])), dec(r["car"]),
                       dec(r["motorcycle"]), r["source"], r["id"]) for r in rows("SELECT * FROM travel_rates")]
    days = {r.valid_from for r in own}
    return sorted(own + [r for r in rules.PUBLISHED if r.valid_from not in days], key=lambda r: r.valid_from)


def _check_rates_open(valid_from: str) -> None:
    # a trip ending in a later month may have started in this one, but not the other way round
    if closed := rows("SELECT max(month) AS month FROM travel_closed_months WHERE month >= ?", (valid_from[:7],))[0]["month"]:
        raise ValueError(f"Sadzby by zmenili uzavretý mesiac {month_label(closed)}. Najprv ho otvor.")


@db.atomic()
def add_rates(form) -> None:
    valid_from = _iso_date(form.get("valid_from"), "účinnosti")
    _check_rates_open(valid_from)
    values = {k: str(_positive(form.get(k), label, limit)) for k, label, limit in (
        ("meals_5", "Stravné 5 až 12 hodín", 1000), ("meals_12", "Stravné nad 12 hodín", 1000),
        ("meals_18", "Stravné nad 18 hodín", 1000), ("car", "Náhrada za km auta", 10),
        ("motorcycle", "Náhrada za km motocykla", 10))}
    try:
        write("travel_rates", None, {"valid_from": valid_from, "source": _text(form, "source"), **values})
    except sqlite3.IntegrityError as e:
        raise ValueError("Sadzby s týmto dátumom si už pridal.") from e


@db.atomic()
def delete_rates(rates_id: int) -> None:
    for r in rows("SELECT valid_from FROM travel_rates WHERE id = ?", (rates_id,)):
        _check_rates_open(r["valid_from"])
        left = min(x.valid_from for x in [*rules.PUBLISHED, *(x for x in rates() if x.id not in (None, rates_id))])
        if rows("SELECT 1 FROM travel_trips WHERE starts_at < ?", (left,)):
            raise ValueError("Bez týchto sadzieb by sa niektoré cesty nedali vypočítať.")
    remove("travel_rates", rates_id, "")


# ---------- months ----------

_MONTHS = ("január február marec apríl máj jún júl august september október november december").split()


def month_label(month: str) -> str:
    return f"{_MONTHS[int(month[5:]) - 1]} {month[:4]}"


def check_month(month: str) -> str:
    if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", month):
        raise ValueError("Neplatný mesiac.")
    return month


def open_trips(first: str, last: str) -> list[Trip]:
    """Trips in months that are not closed, touching the days from first to last."""
    return _load("substr(t.starts_at, 1, 10) <= ? AND substr(t.ends_at, 1, 10) >= ? "
                 "AND substr(t.ends_at, 1, 7) NOT IN (SELECT month FROM travel_closed_months)", (last, first))


def is_closed(month: str) -> bool:
    return bool(rows("SELECT 1 FROM travel_closed_months WHERE month = ?", (month,)))


def close(month: str) -> None:
    year, number = int(month[:4]), int(month[5:])
    if date.today() <= date(year, number, monthrange(year, number)[1]):
        raise ValueError("Mesiac sa ešte neskončil.")
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO travel_closed_months (month) VALUES (?)", (month,))


def reopen(month: str) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM travel_closed_months WHERE month = ?", (month,))


def check_open(month: str) -> None:
    if is_closed(month):
        raise ValueError(f"Mesiac {month_label(month)} je uzavretý. Najprv ho otvor.")


# ---------- trips ----------

@dataclass
class Trip:
    row: dict
    crew: list[dict]
    documents: list[dict]      # without their data
    refuels: list[dict]
    free_meals: dict[int, dict[date, set[str]]]
    rates: list[rules.Rates]
    daily_rounding: bool = False
    warnings: list[str] = field(default_factory=list)

    def __getattr__(self, name):
        try:
            return self.__dict__["row"][name]
        except KeyError as e:
            raise AttributeError(name) from e

    @property
    def start(self) -> datetime:
        return datetime.fromisoformat(self.row["starts_at"])

    @property
    def end(self) -> datetime:
        return datetime.fromisoformat(self.row["ends_at"])

    @property
    def month(self) -> str:
        return self.row["ends_at"][:7]

    @property
    def transport_label(self) -> str:
        return TRANSPORT[self.row["transport"]]

    @cached_property
    def vehicle(self) -> dict:
        return json.loads(self.row["vehicle_json"])

    @property
    def abroad(self) -> rules.Abroad | None:
        r = self.row
        return rules.Abroad(tuple(rules.Stay(s["country"], datetime.fromisoformat(s["entered"]), s["eur"]) for s in self.stays),
                            datetime.fromisoformat(r["abroad_to"]), dec(r["pocket_percent"])) if self.stays else None

    @cached_property
    def stays(self) -> list[dict]:
        """Countries in the order of the trip, eur: the daily rate."""
        return [s | {"eur": rules.in_eur(dec(s["rate"]), dec(s["exchange"]))} for s in json.loads(self.row["stays_json"])]

    @property
    def countries(self) -> str:
        return ", ".join(dict.fromkeys(s["country"] for s in self.stays))

    @cached_property
    def drive(self) -> rules.Drive | None:
        r = self.row
        return rules.drive(self.vehicle, day=r["starts_at"][:10], km=r["km"], special_km=r["special_km"],
                           prices=[dec(p) for p in r["fuel_prices"].split(";")], trailer=bool(r["trailer"]),
                           rates=self.rates, legacy=self.daily_rounding) if self.vehicle else None

    def is_refunded(self, document: dict) -> bool:
        """Fuel for a private vehicle is in the compensation per km."""
        return (document["person_id"] is not None and DOCUMENT_KINDS[document["kind"]].paid
                and not (document["kind"] == FUEL and self.row["transport"] == PRIVATE_CAR))

    def share(self, person_id: int) -> Share:
        mine = [d for d in self.documents if d["person_id"] == person_id and self.is_refunded(d)]
        return Share(self, rules.allowance(self.start, self.end, self.rates, abroad=self.abroad,
                                           free_meals=self.free_meals.get(person_id), daily_rounding=self.daily_rounding),
                     self.drive if self.vehicle and self.vehicle["person_id"] == person_id else None, mine)

    @cached_property
    def shares(self) -> list[tuple[dict, Share]]:
        return [(p, self.share(p["id"])) for p in self.crew]

    @property
    def total(self) -> Decimal:
        return sum((s.total for _, s in self.shares), ZERO)


@dataclass
class Share:
    """What one person gets for one trip."""
    trip: Trip
    days: list[rules.Day]
    drive: rules.Drive | None
    documents: list[dict]

    @property
    def meals(self) -> Decimal:
        return sum((d.meals + d.meals_abroad for d in self.days), ZERO)

    @property
    def pocket(self) -> Decimal:
        return sum((d.pocket for d in self.days), ZERO)

    @property
    def expenses(self) -> Decimal:
        return sum((dec(d["amount"]) for d in self.documents), ZERO)

    @property
    def rounding(self) -> Decimal:
        amount = self.meals + self.pocket
        return rules.up(amount) - amount

    @property
    def total(self) -> Decimal:
        return self.meals + self.pocket + self.rounding + self.expenses + (self.drive.total if self.drive else ZERO)


_DOCUMENT_COLUMNS = ("d.id, d.trip_id, d.kind, d.issued_on, d.amount, d.person_id, d.car_id, d.quantity, d.note, d.filename, d.mime, d.sha256, "
                     "length(d.data) AS size, p.name AS person")


def _load(where: str, args=()) -> list[Trip]:
    with db.tx() as c:
        trips = [dict(r) for r in c.execute(f"SELECT * FROM travel_trips t WHERE {where} ORDER BY starts_at, id", args)]
        crew, documents, meals, fuel = {}, {}, {}, {}
        ids = [t["id"] for t in trips]
        marks = ", ".join("?" * len(ids))
        for r in c.execute(f"SELECT w.trip_id, p.* FROM travel_crew w JOIN travel_people p ON p.id = w.person_id "
                           f"WHERE w.trip_id IN ({marks}) ORDER BY p.name COLLATE NOCASE", ids):
            crew.setdefault(r["trip_id"], []).append(dict(r))
        for r in c.execute(f"SELECT {_DOCUMENT_COLUMNS} FROM travel_documents d LEFT JOIN travel_people p "
                           f"ON p.id = d.person_id WHERE d.trip_id IN ({marks}) ORDER BY d.issued_on, d.id", ids):
            documents.setdefault(r["trip_id"], []).append(dict(r))
        for r in c.execute(f"SELECT * FROM travel_free_meals WHERE trip_id IN ({marks})", ids):
            meals.setdefault(r["trip_id"], {}).setdefault(r["person_id"], {}).setdefault(
                date.fromisoformat(r["day"]), set()).add(r["meal"])
        for r in c.execute(f"SELECT l.trip_id, r.* FROM travel_trip_refuels l JOIN ({_REFUEL_SELECT}) r ON r.id = l.refuel_id "
                           f"WHERE l.trip_id IN ({marks}) ORDER BY r.fueled_on, r.id", ids):
            fuel.setdefault(r["trip_id"], []).append(dict(r))
        legacy = {r["month"] for r in c.execute("SELECT month FROM travel_closed_months WHERE daily_rounding = 1")}
    current = rates()
    found = [Trip(t, crew.get(t["id"], []), documents.get(t["id"], []), fuel.get(t["id"], []),
                  meals.get(t["id"], {}), current, daily_rounding=t["ends_at"][:7] in legacy) for t in trips]
    for trip in found:
        trip.warnings = _warnings(trip)
    return found


def load(trip_id: int) -> Trip | None:
    return next(iter(_load("t.id = ?", (trip_id,))), None)


def in_month(month: str) -> list[Trip]:
    return _load("substr(t.ends_at, 1, 7) = ?", (month,))


def _span(start: str, end: str) -> str:
    a, b = datetime.fromisoformat(start), datetime.fromisoformat(end)
    return f"{a:%d.%m.%Y %H:%M} – {b:%H:%M}" if a.date() == b.date() else f"{a:%d.%m.%Y %H:%M} – {b:%d.%m.%Y %H:%M}"


def _warnings(trip: Trip) -> list[str]:
    """Conflicts do not block saving: the user knows which of the two records is wrong."""
    found = []
    with db.tx() as c:
        overlapping = "t.id != ? AND t.starts_at < ? AND t.ends_at > ?"
        args = (trip.id, trip.ends_at, trip.starts_at)
        for r in c.execute(f"SELECT t.*, p.name FROM travel_trips t JOIN travel_crew w ON w.trip_id = t.id "
                           f"JOIN travel_people p ON p.id = w.person_id WHERE {overlapping} AND w.person_id IN "
                           f"(SELECT person_id FROM travel_crew WHERE trip_id = ?) ORDER BY t.starts_at", (*args, trip.id)):
            found.append(f"{r['name']} má v tom istom čase inú cestu: {r['destination']}, {_span(r['starts_at'], r['ends_at'])}.")
        if trip.vehicle_id:
            for r in c.execute(f"SELECT * FROM travel_trips t WHERE {overlapping} AND t.vehicle_id = ?", (*args, trip.vehicle_id)):
                found.append(f"Vozidlo {trip.vehicle['plate']} je v tom istom čase na inej ceste: {r['destination']}, "
                             f"{_span(r['starts_at'], r['ends_at'])}.")
        for r in c.execute("SELECT DISTINCT a.filename, t.id, t.destination, t.starts_at, t.ends_at FROM travel_documents a "
                           "JOIN travel_documents b ON b.id != a.id AND (b.sha256 = a.sha256 OR (a.qr != '' AND b.qr = a.qr)) "
                           "JOIN travel_trips t ON t.id = b.trip_id WHERE a.trip_id = ? AND a.sha256 != ''", (trip.id,)):
            where = "na tejto ceste viackrát" if r["id"] == trip.id else \
                f"aj pri inej ceste: {r['destination']}, {_span(r['starts_at'], r['ends_at'])}"
            found.append(f"Doklad {r['filename']} je priložený {where}.")
        if trip.transport == "company_car" and c.execute("SELECT 1 FROM travel_cars WHERE archived = 0").fetchone() \
                and not c.execute("SELECT 1 FROM travel_rides WHERE trip_id = ?", (trip.id,)).fetchone():
            found.append("Cesta služobným vozidlom nie je v knihe jázd.")
    for d in trip.documents:
        if DOCUMENT_KINDS[d["kind"]].on_trip and not trip.starts_at[:10] <= d["issued_on"] <= trip.ends_at[:10]:
            found.append(f"{DOCUMENT_KINDS[d['kind']].label} z {date.fromisoformat(d['issued_on']):%d.%m.%Y} nie je z času cesty.")
        if trip.is_refunded(d) and not d["size"]:
            found.append(f"{DOCUMENT_KINDS[d['kind']].label} z {date.fromisoformat(d['issued_on']):%d.%m.%Y} nemá priložený súbor.")
    if missing := [c for c in places.countries(trip.destination) if c not in {s["country"] for s in trip.stays}]:
        found.append(f"Podľa cieľa {trip.destination} chýba medzi krajinami na ceste {', '.join(missing)}, preto sa stravné tejto krajiny nepočíta. "
                     "Doplníš ju cez Upraviť.")
    if trip.vehicle and not (trip.vehicle["agreed_on"] and trip.vehicle["agreed_on"] <= trip.starts_at[:10]):
        found.append(f"Vozidlo {trip.vehicle['plate']} nemá pred cestou písomnú dohodu o používaní, ktorú žiada § 7 ods. 1.")
    for r in trip.refuels:
        day = date.fromisoformat(r["fueled_on"])
        if not r["size"]:
            found.append(f"Tankovanie z {day:%d.%m.%Y} nemá priložený doklad.")
        if not trip.start.date() - timedelta(days=REFUEL_DAYS) <= day <= trip.end.date() + timedelta(days=REFUEL_DAYS):
            found.append(f"Tankovanie z {day:%d.%m.%Y} je od cesty vzdialené viac ako mesiac.")
    return found


MOMENT_YEARS = (2000, 2099)  # anything else is a typo such as 0226


def _shown(moment: datetime) -> str:
    return f"{moment.day}. {moment.month}. {moment.year:04} {moment:%H:%M}"


def _moment(form, key: str, label: str) -> datetime:
    try:
        moment = datetime.fromisoformat(form.get(key) or "")
    except ValueError as e:
        raise ValueError(f"{label}: zadaj dátum a čas.") from e
    if not MOMENT_YEARS[0] <= moment.year <= MOMENT_YEARS[1]:
        raise ValueError(f"{label}: skontroluj rok, zadané je {_shown(moment)}.")
    return moment.replace(second=0, microsecond=0, tzinfo=None)


def whole_km(form, key: str, label: str) -> int:
    try:
        km = dec(form.get(key))
    except ValueError as e:
        raise ValueError(f"{label}: zadaj platné číslo.") from e
    if not 0 <= km <= 20000:
        raise ValueError(f"{label}: zadaj číslo od 0 do 20000.")
    return rules.whole_km(km)


def check(trip_id: int | None, form, file: tuple[str, bytes] = ("", b""), more_refuels: list[dict] = ()) -> tuple[dict, list[int], list[int], list[dict]]:
    """What save would store: the trip, ids of the crew, ids of the stored refuellings and the new ones."""
    start, end = _moment(form, "starts_at", "Začiatok cesty"), _moment(form, "ends_at", "Koniec cesty")
    if start >= end:
        raise ValueError("Koniec cesty musí byť po jej začiatku.")
    if (end - start).days > 366:
        raise ValueError("Cesta môže trvať najviac rok.")
    rules.rates_on(start.date().isoformat(), rates())
    known = {p["id"]: p for p in people()}
    crew = sorted({int(i) for i in form.getlist("crew") if i.isdigit()} & set(known))
    if not crew:
        raise ValueError("Posádka: vyber aspoň jednu osobu.")
    transport = _choice(form, "transport", TRANSPORT, "Doprava")
    chosen, new_refuels = [], []
    values = {
        "starts_at": start.isoformat(timespec="minutes"), "ends_at": end.isoformat(timespec="minutes"),
        "origin": _required(form, "origin", "Odkiaľ"), "destination": _required(form, "destination", "Kam"),
        "purpose": _required(form, "purpose", "Účel cesty"), "transport": transport, "note": _text(form, "note"),
        "vehicle_id": None, "vehicle_json": "{}", "km": 0, "special_km": 0, "trailer": 0, "fuel_prices": "", "fuel_source": "",
        "country": "", "stays_json": "[]", "abroad_to": "", "pocket_percent": "0",
    }
    if transport == PRIVATE_CAR:
        values |= _drive_values(form, crew, known)
        if values["fuel_source"] == "receipt":
            chosen = [r for r in refuels() if str(r["id"]) in form.getlist("refuels") and r["vehicle_id"] == values["vehicle_id"]]
            new_refuels = [*more_refuels]
            if _has_refuel(form, file):
                new_refuels.append(refuel_values(form, values["vehicle_id"], file_values(*file)))
            if not chosen and not new_refuels:
                raise ValueError("Tankovanie: vyber aspoň jedno zo zoznamu alebo pridaj nové.")
            values["fuel_prices"] = ";".join(r["price"] for r in chosen + new_refuels)
    if _text(form, "country"):
        values |= _abroad_values(form, start, end)
    old = load(trip_id) if trip_id is not None else None
    if trip_id is not None and not old:
        raise ValueError("Cesta už neexistuje.")
    if old:
        check_open(old.month)
    check_open(values["ends_at"][:7])
    if old and (lost := {d["person"] for d in old.documents if d["person_id"] and d["person_id"] not in crew}):
        raise ValueError(f"Doklady na tejto ceste zaplatili: {', '.join(sorted(lost))}. Najprv ich zmeň, až potom odober z posádky.")
    return values, crew, [r["id"] for r in chosen], new_refuels


@db.atomic()
def save(trip_id: int | None, form, file: tuple[str, bytes] = ("", b""), more_refuels: list[dict] = ()) -> int:
    """form: a multi-dict, `crew` and `refuels` repeat. file: receipt of a new refuelling, its name and data.
    more_refuels: other new ones as from refuel_values."""
    values, crew, linked, new_refuels = check(trip_id, form, file, more_refuels)
    linked = linked + [write("travel_refuels", None, r) for r in new_refuels]
    trip_id = write("travel_trips", trip_id, values)
    start, end = datetime.fromisoformat(values["starts_at"]), datetime.fromisoformat(values["ends_at"])
    days = {d.isoformat() for d in rules.days_between(start, end)}
    with db.tx() as c:
        c.execute(f"DELETE FROM travel_crew WHERE trip_id = ? AND person_id NOT IN ({', '.join('?' * len(crew))})", (trip_id, *crew))
        c.executemany("INSERT OR IGNORE INTO travel_crew (trip_id, person_id) VALUES (?, ?)", [(trip_id, p) for p in crew])
        c.execute("DELETE FROM travel_trip_refuels WHERE trip_id = ?", (trip_id,))
        c.executemany("INSERT INTO travel_trip_refuels (trip_id, refuel_id) VALUES (?, ?)", [(trip_id, r) for r in linked])
        c.execute(f"DELETE FROM travel_free_meals WHERE trip_id = ? AND day NOT IN ({', '.join('?' * len(days))})", (trip_id, *days))
    return trip_id


def _drive_values(form, crew: list[int], known: dict) -> dict:
    vehicle = next((v for v in vehicles() if str(v["id"]) == form.get("vehicle_id")), None)
    if not vehicle:
        raise ValueError("Vozidlo: vyber súkromné vozidlo.")
    if vehicle["person_id"] not in crew:
        raise ValueError(f"Náhrada za vozidlo patrí osobe {known[vehicle['person_id']]['name']}, preto musí byť v posádke.")
    km, special = whole_km(form, "km", "Kilometre"), 0
    if not km:
        raise ValueError("Kilometre: zadaj, koľko kilometrov cesta mala.")
    if rules.NORMS[vehicle["norm"]].special:
        special = whole_km(form, "special_km", "Z toho v meste alebo po diaľnici")
        if special > km:
            raise ValueError("Kilometrov v meste alebo po diaľnici nemôže byť viac ako všetkých.")
    source = _choice(form, "fuel_source", FUEL_SOURCES, "Zdroj ceny paliva")
    price = str(_positive(form.get("fuel_prices"), "Cena paliva", 100)) if source == "statistics" else ""
    return {"vehicle_id": vehicle["id"], "vehicle_json": db.dumps(vehicle), "km": km, "special_km": special,
            "trailer": int(form.get("trailer") == "1"), "fuel_prices": price, "fuel_source": source}


# fields of one country in the form of a trip, every one is sent as many times as there are countries
STAY = ("country", "entered", "rate", "currency", "exchange")


def stay_rows(form) -> list[dict]:
    """Rows of the form as they were filled in."""
    columns = [form.getlist(f"stay_{key}") for key in STAY]
    return [dict(zip(STAY, (" ".join(str(v).split()) for v in row))) for row in zip(*columns)]


def _stay_values(row: dict) -> dict:
    if not (country := row["country"]):
        raise ValueError("Krajiny na ceste: vyber krajinu.")
    entered = _moment(row, "entered", f"{country}, vstup do krajiny")
    known = COUNTRIES.get(country)
    # trips from older versions have all rates in EUR
    currency = known.currency if known and row["currency"] != "EUR" else "EUR"
    rate = _positive(row["rate"], f"{country}, stravné na deň", 100_000)
    exchange = _positive(row["exchange"], f"{country}, kurz {currency}", 100_000) if currency != "EUR" else 1
    return {"country": country, "entered": entered.isoformat(timespec="minutes"), "rate": str(rate), "currency": currency, "exchange": str(exchange)}


def percent(value: str) -> str:
    try:
        pocket = dec(value)
    except ValueError as e:
        raise ValueError("Vreckové: zadaj platné číslo.") from e
    if not 0 <= pocket <= 40:
        raise ValueError("Vreckové môže byť najviac 40 % stravného (§ 14).")
    return str(pocket)


def _abroad_values(form, start: datetime, end: datetime) -> dict:
    country, stays = _text(form, "country"), sorted((_stay_values(r) for r in stay_rows(form)), key=lambda s: s["entered"])
    if country not in {s["country"] for s in stays}:
        raise ValueError(f"Krajiny na ceste: chýba cieľ {country}.")
    returned = _moment(form, "abroad_to", "Návrat do SR")
    times = [datetime.fromisoformat(s["entered"]) for s in stays]
    if times[0] < start:
        raise ValueError(f"{stays[0]['country']}: vstup do krajiny ({_shown(times[0])}) nemôže byť pred začiatkom cesty ({_shown(start)}).")
    if returned <= times[-1]:
        raise ValueError(f"Návrat do SR ({_shown(returned)}) musí byť po vstupe do krajiny {stays[-1]['country']} ({_shown(times[-1])}).")
    if returned > end:
        raise ValueError(f"Návrat do SR ({_shown(returned)}) nemôže byť po konci cesty ({_shown(end)}).")
    if len(set(times)) < len(times):
        raise ValueError("Do dvoch krajín sa nedá vstúpiť v rovnakom čase.")
    rate_of = {}
    for s in stays:
        if rate_of.setdefault(s["country"], (dec(s["rate"]), s["currency"], dec(s["exchange"]))) != (dec(s["rate"]), s["currency"], dec(s["exchange"])):
            raise ValueError(f"{s['country']}: sadzba a kurz musia byť pri každom vstupe rovnaké.")
    return {"country": country, "stays_json": db.dumps(stays), "abroad_to": returned.isoformat(timespec="minutes"), "pocket_percent": percent(form.get("pocket_percent"))}


def _current_trip(trip: Trip) -> Trip:
    actual = load(trip.id)
    if not actual:
        raise ValueError("Cesta už neexistuje.")
    check_open(actual.month)
    if actual.row != trip.row:
        raise ValueError("Cesta sa medzitým zmenila. Obnov stránku.")
    return actual


@db.atomic()
def _as_form(trip: Trip) -> dict:
    """The stored trip as its form sends it, lists for what repeats."""
    statistics = trip.fuel_source == "statistics"
    return {k: str(v) for k, v in trip.row.items() if k not in ("id", "vehicle_json", "stays_json", "vehicle_id", "trailer")} | {
        "vehicle_id": str(trip.vehicle_id or ""), "trailer": str(trip.trailer), "fuel_prices": trip.fuel_prices if statistics else "",
        "crew": [str(p["id"]) for p in trip.crew], "refuels": [str(r["id"]) for r in trip.refuels],
        **{f"stay_{k}": [str(s[k]) for s in trip.stays] for k in STAY}}


BULK = ("purpose", "leaves_at", "returns_at", "km", "special_km")


def chosen_trips(ids: list[str]) -> list[Trip]:
    found = [t for i in dict.fromkeys(ids) if i.isdecimal() and (t := load(int(i)))]
    if not found:
        raise ValueError("Označ aspoň jednu cestu.")
    if len(found) != len(set(ids)):
        raise ValueError("Niektorá z ciest už neexistuje. Obnov stránku.")
    return found


@db.atomic()
def change_trips(trips: list[Trip], form) -> None:
    """The same change of more trips, an empty field keeps what they have. Nothing is saved when one of them refuses it."""
    new = {k: value for k in BULK if (value := _text(form, k))}
    if not new:
        raise ValueError("Vyplň aspoň jeden údaj, ktorý chceš zmeniť.")
    for trip in trips:
        try:
            values = _as_form(trip) | {k: new[k] for k in ("purpose", "km", "special_km") if k in new}
            if trip.transport != PRIVATE_CAR and ("km" in new or "special_km" in new):
                raise ValueError("Kilometre sa dajú zmeniť iba pri súkromnom vozidle.")
            for key, clock in (("starts_at", "leaves_at"), ("ends_at", "returns_at")):
                if clock in new:
                    values[key] = f"{values[key][:10]}T{new[clock]}"
            save(trip.id, FormData([(k, v) for k, value in values.items() for v in (value if isinstance(value, list) else [value])]))
        except ValueError as e:
            raise ValueError(f"{trip.start:%d.%m.%Y}, {trip.destination}: {e}") from e


def delete(trip: Trip) -> None:
    trip = _current_trip(trip)
    for document in trip.documents:
        if document["car_id"]:
            check_open(document["issued_on"][:7])
    for ride in rows("SELECT starts_at FROM travel_rides WHERE trip_id = ?", (trip.id,)):
        check_open(ride["starts_at"][:7])
    remove("travel_trips", trip.id, "")


@db.atomic()
def save_free_meals(trip: Trip, form) -> None:
    """Fields are named meal_<person>_<day>_<meal>."""
    trip = _current_trip(trip)
    chosen = [(trip.id, p["id"], day.isoformat(), meal) for p in trip.crew for day in rules.days_between(trip.start, trip.end)
              for meal in rules.MEALS if form.get(f"meal_{p['id']}_{day}_{meal}") == "1"]
    with db.tx() as c:
        c.execute("DELETE FROM travel_free_meals WHERE trip_id = ?", (trip.id,))
        c.executemany("INSERT INTO travel_free_meals (trip_id, person_id, day, meal) VALUES (?, ?, ?, ?)", chosen)


# ---------- documents ----------

def prepare_file(data: bytes) -> tuple[str, str, bytes]:
    """(mime, extension, data) to store. Photos are made smaller, a PDF is kept as it is."""
    if data.startswith(b"%PDF-"):
        if len(data) > MAX_BYTES:
            raise ValueError(f"PDF je väčšie ako {MAX_BYTES // 1_000_000} MB.")
        return "application/pdf", ".pdf", data
    if len(data) > MAX_PHOTO:
        raise ValueError(f"Fotka je väčšia ako {MAX_PHOTO // 1_000_000} MB.")
    try:
        image = Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP"))
        image = ImageOps.exif_transpose(image).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise ValueError("Doklad musí byť PDF, JPG, PNG alebo WEBP.") from e
    image.thumbnail((PHOTO_SIZE, PHOTO_SIZE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=80, optimize=True)
    return "image/jpeg", ".jpg", out.getvalue()


def file_values(filename: str, data: bytes) -> dict:
    """Columns that store a file, none when there is not any."""
    if not data:
        return {}
    mime, extension, stored = prepare_file(data)
    stem = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]+', "-", filename).rsplit(".", 1)[0][:80] or "doklad"
    # hash of the original, so that the same photo is recognised
    return {"filename": stem + extension, "mime": mime, "sha256": sha256(data).hexdigest(), "data": stored}


def document_kinds(trip: Trip) -> dict[str, DocumentKind]:
    return {k: v for k, v in DOCUMENT_KINDS.items() if k != FUEL or trip.transport != PRIVATE_CAR}


def document_amount(form, kind: str, label: str = "Suma") -> str:
    """An empty field must not become zero, except for a document that is not paid back."""
    if DOCUMENT_KINDS[kind].paid and not _text(form, "amount"):
        raise ValueError(f"{label}: vyplň sumu z dokladu.")
    return str(parse_amount(form.get("amount"), label))


def car_values(form, kind: str, amount: Decimal) -> dict:
    """What the logbook of a company car needs on top of an ordinary document."""
    net = str(parse_amount(form.get("net"), "Suma bez DPH")) if _text(form, "net") else ""
    if net and dec(net) > amount:
        raise ValueError("Suma bez DPH nemôže byť vyššia ako suma s DPH.")
    return {"net": net, "quantity": str(_positive(form.get("quantity"), "Natankované množstvo", 10000))
            if kind == FUEL and _text(form, "quantity") else ""}


def document_values(trip: Trip, form) -> dict:
    check_open(trip.month)
    kind = _choice(form, "kind", document_kinds(trip), "Druh dokladu")
    person = form.get("person_id") or ""
    if person and person not in {str(p["id"]) for p in trip.crew}:
        raise ValueError("Zaplatil: vyber niekoho z posádky alebo firmu.")
    amount, extra = document_amount(form, kind), {}
    issued_on = _iso_date(form.get("issued_on"), "dokladu")
    if form.get("car_id"):
        check_open(issued_on[:7])
        if trip.transport != "company_car":
            raise ValueError("Doklad k služobnému vozidlu patrí iba k ceste služobným vozidlom.")
        car = _choice(form, "car_id", {str(r["id"]) for r in rows("SELECT id FROM travel_cars")}, "Služobné vozidlo")
        extra = {"car_id": int(car)} | car_values(form, kind, dec(amount))
    return {"trip_id": trip.id, "kind": kind, "issued_on": issued_on,
            "amount": amount, "person_id": int(person) if person else None,
            "note": _text(form, "note")} | extra


@db.atomic()
def add_document(trip: Trip, form, filename: str = "", data: bytes = b"") -> None:
    write("travel_documents", None, document_values(_current_trip(trip), form) | file_values(filename, data))


@db.atomic()
def delete_document(trip: Trip, document_id: int) -> None:
    trip = _current_trip(trip)
    for document in trip.documents:
        if document["id"] == document_id and document["car_id"]:
            check_open(document["issued_on"][:7])
    with db.tx() as c:
        c.execute("DELETE FROM travel_documents WHERE id = ? AND trip_id = ?", (document_id, trip.id))


def document_file(trip_id: int, document_id: int) -> dict | None:
    return next(iter(rows("SELECT filename, mime, data FROM travel_documents WHERE id = ? AND trip_id = ? AND length(data) > 0",
                           (document_id, trip_id))), None)


def trim_files(limit: int) -> int:
    """Leave out the oldest files above the limit (bytes). Only for the copy sent by e-mail, whose size is
    limited. Returns how many were left out."""
    total, dropped = 0, []
    for r in rows("SELECT 'travel_documents' AS source, id, issued_on AS day, length(data) AS size FROM travel_documents "
                   "WHERE length(data) > 0 UNION ALL SELECT 'travel_refuels', id, fueled_on, length(data) FROM travel_refuels "
                   "WHERE length(data) > 0 UNION ALL SELECT 'travel_car_costs', id, bought_on, length(data) FROM travel_car_costs "
                   "WHERE length(data) > 0 UNION ALL SELECT 'travel_receipts', id, substr(uploaded_at, 1, 10), length(data) "
                   "FROM travel_receipts WHERE length(data) > 0 ORDER BY day DESC, id DESC"):
        total += r["size"]
        if total > limit:
            dropped.append(r)
    with db.tx() as c:
        kept = c.execute("UPDATE history_files SET data = NULL WHERE data IS NOT NULL").rowcount  # of deleted documents, only for an undo
        journal.remove(c)
        for r in dropped:
            c.execute(f"UPDATE {r['source']} SET data = x'' WHERE id = ?", (r["id"],))
        journal.install(c)
    if dropped or kept:
        conn = db.connect()
        try:
            conn.execute("VACUUM")
        finally:
            conn.close()
    return len(dropped)


# ---------- monthly statement ----------

@dataclass
class Month:
    """One row of the yearly overview."""
    month: str
    trips: list[Trip]
    closed: bool
    person_id: int | None = None  # only the trips and money of this person

    @property
    def label(self) -> str:
        return month_label(self.month)

    @property
    def name(self) -> str:
        return _MONTHS[int(self.month[5:]) - 1]

    @property
    def total(self) -> Decimal:
        return sum((self.amount(t) for t in self.trips), ZERO)

    def amount(self, trip: Trip) -> Decimal:
        return trip.total if self.person_id is None else trip.share(self.person_id).total

    @property
    def km(self) -> int:
        return sum(t.km for t in self.trips if self.person_id is None or t.vehicle and t.vehicle["person_id"] == self.person_id)

    @property
    def crew(self) -> list[str]:
        return sorted({p["name"] for t in self.trips for p in t.crew}, key=str.casefold)

    @property
    def to_check(self) -> int:
        return sum(bool(t.warnings) for t in self.trips)

    @cached_property
    def statements(self) -> list[Statement]:
        return [s for s in statements(self.month, self.trips) if self.person_id in (None, s.person["id"])]

    def sum(self, key: str) -> Decimal:
        """Of one part of the statements, for all people."""
        return sum((getattr(s, key) for s in self.statements), ZERO)


def years() -> set[str]:
    return {r["year"] for r in rows("SELECT DISTINCT substr(ends_at, 1, 4) AS year FROM travel_trips")}


def travellers(year: str) -> list[dict]:
    """People with a trip in the year."""
    return rows("SELECT id, name FROM travel_people WHERE id IN (SELECT w.person_id FROM travel_crew w JOIN travel_trips t "
                "ON t.id = w.trip_id WHERE substr(t.ends_at, 1, 4) = ?) ORDER BY name COLLATE NOCASE, id", (year,))


def whole_month(month: str) -> Month:
    return Month(month, in_month(month), is_closed(month))


def in_year(year: str, person_id: int | None = None) -> list[Month]:
    """All twelve months, also those without trips."""
    trips = [t for t in _load("substr(t.ends_at, 1, 4) = ?", (year,)) if person_id is None or person_id in {p["id"] for p in t.crew}]
    closed = {r["month"] for r in rows("SELECT month FROM travel_closed_months")}
    return [Month(m, [t for t in trips if t.month == m], m in closed, person_id) for m in (f"{year}-{n:02}" for n in range(1, 13))]


@dataclass
class Statement:
    """Everything one person gets for the trips of one month."""
    person: dict
    month: str
    shares: list[Share]

    @property
    def meals(self) -> Decimal:
        return sum((s.meals for s in self.shares), ZERO)

    @property
    def pocket(self) -> Decimal:
        return sum((s.pocket for s in self.shares), ZERO)

    @property
    def rounding(self) -> Decimal:
        return sum((s.rounding for s in self.shares), ZERO)

    @property
    def basic(self) -> Decimal:
        return sum((s.drive.basic for s in self.shares if s.drive), ZERO)

    @property
    def fuel(self) -> Decimal:
        return sum((s.drive.fuel for s in self.shares if s.drive), ZERO)

    @property
    def expenses(self) -> Decimal:
        return sum((s.expenses for s in self.shares), ZERO)

    @property
    def total(self) -> Decimal:
        return sum((s.total for s in self.shares), ZERO)

    @property
    def label(self) -> str:
        return month_label(self.month)


def statements(month: str, trips: list[Trip] | None = None) -> list[Statement]:
    found: dict[int, Statement] = {}
    for trip in in_month(month) if trips is None else trips:
        for person, share in trip.shares:
            found.setdefault(person["id"], Statement(person, month, [])).shares.append(share)
    return sorted(found.values(), key=lambda s: s.person["name"].casefold())
