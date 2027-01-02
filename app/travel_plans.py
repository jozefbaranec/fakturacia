"""Regular trips without documents: the same trip on chosen days of the week, on some of them another frequent route. The user first sees the days and
confirms those on which the trip took place, only then the trips are saved. The settings are kept for the next month.

The waiting receipts (app/receipts.py) are shown with the days they prove. Those from other days or places are offered
as further trips in the same list.

When the Statistical Office does not answer or has no price for the day yet, the price of the fuel comes from the last refuelling before the trip. Such a
refuelling is then linked to the trip, so that the trip names the right proof of the price."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from starlette.datastructures import FormData

from . import db, exchange_rates, fuel_prices, holidays, logbook, places, receipts, travel
from .calc import dec
from .invoices import _iso_date
from .receipts import Receipt, Suggestion
from .travel import FUEL, PRIVATE_CAR, PROOF

WEEKDAYS = ("pondelok", "utorok", "streda", "štvrtok", "piatok", "sobota", "nedeľa")
MAX_DAYS = 366
MAX_NIGHTS = 30
_TEXTS = ("origin", "destination", "purpose", "transport", "note", "vehicle_id", "km", "special_km", "trailer", "leaves_at", "returns_at",
          "nights", "country", "abroad_rate", "pocket_percent", "border_out", "border_back")
ROUTES = tuple(f"route_{n}" for n in range(7))  # by the day of the week: id of a frequent route instead of the main one
_LISTS = ("crew", "weekdays", "holidays")
# where the prices of the fuel come from
AUTO, OFFICE, REFUELS, NO_PRICES = "auto", "office", "refuels", ""
_CHANGED = "Bločky sa medzitým zmenili. Skontroluj zoznam znova."


def _receipt_version(items: list[Receipt]) -> str:
    """A second reading can change the amount or payer without changing the receipt ID."""
    if not items:
        return ""
    data = json.dumps([(r.row, r.form) for r in items], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass
class Refuel:
    """A refuelling whose price can be used for later trips."""
    day: date
    price: str
    refuel_id: int = 0                # of a stored one
    receipt: Receipt | None = None    # or a waiting receipt

    @property
    def key(self) -> str:
        """Sent by the form, so that a changed receipt is noticed."""
        return "|".join((f"w{self.receipt.row['id']}" if self.receipt else f"r{self.refuel_id}", self.day.isoformat(), self.price))

    def label(self, trip_day: date) -> str:
        far = ", viac ako mesiac pred cestou" if (trip_day - self.day).days > travel.REFUEL_DAYS else ""
        return f"Z tankovania {self.day:%d.%m.%Y}{far}."


@dataclass
class Day:
    """One proposed trip."""
    day: date
    price: str = ""            # of the fuel, as it is shown in the field
    note: str = ""             # why the price is missing, what to choose from
    skipped: str = ""          # why the trip cannot be created
    values: FormData | None = field(default=None, repr=False)
    receipts: list[Receipt] = field(default_factory=list)   # added to the trip when it is created
    to_check: list[Receipt] = field(default_factory=list)   # of that day, but the user has to look at them first
    conflict: str = ""         # a receipt from another town
    fuel_town: str = ""        # fuel from another town: bought on the way, or the trip was there
    other: str = ""            # another trip on that day, at a different time
    late: str = ""             # a receipt proves that the trip started earlier
    unagreed: bool = False     # before the agreement on the use of the vehicle
    receipt_price: bool = False
    refuel: Refuel | None = None   # an earlier one the price is from

    @property
    def id(self) -> str:
        return self.day.isoformat()

    @property
    def vehicle_id(self) -> str:
        """Of the private vehicle, the routes of one list can have different ones."""
        return self.values["vehicle_id"] if self.values and self.values["transport"] == PRIVATE_CAR else ""

    @property
    def weekday(self) -> str:
        return WEEKDAYS[self.day.weekday()]

    @property
    def weekend(self) -> bool:
        return self.day.weekday() > 4

    @property
    def sure(self) -> bool:
        """Can be marked without asking the user."""
        return not (self.skipped or self.other or self.conflict or self.fuel_town or self.weekend or self.unagreed)

    @property
    def version(self) -> str:
        return _receipt_version(self.receipts)


@dataclass
class Extra:
    """A trip outside the regular ones, put together from receipts."""
    suggestion: Suggestion
    values: dict             # of the trip form, without the crew
    crew: list[str]
    rest: str                # a weekend or a holiday
    problem: str = ""        # why it cannot be confirmed in the list
    price: str = ""
    note: str = ""
    refuel: Refuel | None = None
    instead: bool = False    # of a regular trip on that day, the user has to choose
    unagreed: bool = False   # as in Day

    @property
    def day(self) -> date:
        return self.suggestion.day

    @property
    def id(self) -> str:
        return self.suggestion.ids

    @property
    def version(self) -> str:
        return _receipt_version(self.suggestion.receipts)

    @property
    def arrival(self) -> str:
        return receipts.arrival(self.suggestion.receipts, self.values["destination"])

    @property
    def private(self) -> bool:
        return self.values["transport"] == PRIVATE_CAR

    @property
    def needs_price(self) -> bool:
        return self.private and self.values["fuel_source"] == "statistics"

    @property
    def complete(self) -> bool:
        """Can be marked without asking the user for anything."""
        return not (self.problem or self.rest or self.instead or self.unagreed) and bool(self.values["purpose"] and (self.values["km"] or not self.private)
                                                        and (self.price or not self.needs_price))


@dataclass
class Overview:
    days: list[Day]
    extras: list[Extra] = field(default_factory=list)
    left: int = 0  # other waiting receipts of the period and those without a day

    @property
    def routes(self) -> set[tuple[str, str]]:
        return {(d.values["origin"], d.values["destination"]) for d in self.days if d.values}

    @property
    def vehicle_ids(self) -> set[str]:
        """Private vehicles of the regular trips."""
        return {d.vehicle_id for d in self.days if d.vehicle_id and not d.skipped}

    @property
    def weeks(self) -> list[tuple[str, list[Day]]]:
        """Working days by the week."""
        found: dict[date, list[Day]] = {}
        for row in self.days:
            if not row.weekend:
                found.setdefault(row.day - timedelta(days=row.day.weekday()), []).append(row)
        return [(f"{monday:%d.%m.} – {monday + timedelta(days=4):%d.%m.%Y}", rows) for monday, rows in found.items()]

    @property
    def weekends(self) -> list[Day]:
        return [d for d in self.days if d.weekend]

    @property
    def with_receipts(self) -> bool:
        return bool(self.extras or self.left or any(d.receipts or d.to_check for d in self.days))


def settings(form) -> dict:
    """Everything except the period, as it is stored."""
    lists = {k: sorted(set(form.getlist(k))) for k in _LISTS}
    return {k: (form.get(k) or "").strip() for k in _TEXTS} | lists | {
        k: (form.get(k) or "").strip() if k[-1] in lists["weekdays"] else "" for k in ROUTES}


def fingerprint(form) -> str:
    """Tells whether the days on the screen still belong to the settings."""
    values = settings(form)
    chosen = {values[k] for k in ROUTES if values[k]}
    # a route can be changed on another page in the meantime
    routes = [{k: v for k, v in r.items() if k != "trips"} for r in travel.routes() if str(r["id"]) in chosen] if chosen else []
    return db.dumps(values | {k: form.get(k) or "" for k in ("first", "last")} | {"routes": sorted(routes, key=lambda r: r["id"])})


def missing_routes(values: dict) -> list[str]:
    """Keys of the settings with a frequent route that was deleted."""
    known = {str(r["id"]) for r in travel.routes()}
    return [k for k in ROUTES if values.get(k) and values[k] not in known]


def _of_route(values: dict, route: dict) -> dict:
    """The main trip changed to another route. What the route does not know stays, but never the distance or the border of another one."""
    if not route["country"] and len(abroad := places.countries(route["destination"])) == 1:
        route = route | {"country": abroad[0]}  # saved without it, the trip must not count as one in Slovakia
    if route["country"] != values["country"]:
        values |= {"abroad_rate": "", "border_out": "", "border_back": ""}
        if not values["country"]:
            values["pocket_percent"] = db.get_settings()["travel_pocket_percent"]
    values |= {k: route[k] for k in ("origin", "destination", "country")} | {k: route[k] for k in ("purpose", *travel.ROUTE_TIMES) if route[k]}
    if route["vehicle_id"]:
        values |= {"transport": PRIVATE_CAR, "vehicle_id": str(route["vehicle_id"])}
    return values | {"km": str(route["km"] or ""), "special_km": str(route["special_km"] or "")}


def _clock(form, key: str, label: str) -> time:
    try:
        return time.fromisoformat(form.get(key) or "").replace(second=0, microsecond=0, tzinfo=None)
    except ValueError as e:
        raise ValueError(f"{label}: zadaj čas.") from e


def _trip_values(form, day: date, routes: dict[str, dict]) -> FormData:
    """The day as the form of a single trip. routes: the frequent ones by the id"""
    chosen = settings(form)
    if not (route_id := chosen[ROUTES[day.weekday()]]):
        return _values_of(chosen, day)
    if not (route := routes.get(route_id)):
        raise ValueError(f"Trasa pre {WEEKDAYS[day.weekday()]} už neexistuje. Vyber inú.")
    try:
        return _values_of(_of_route(chosen, route), day)
    except ValueError as e:
        raise ValueError(f"Trasa {route['origin']} – {route['destination']}: {e} Údaje trasy upravíš v časti Ľudia, vozidlá a sadzby.") from e


def _values_of(form: dict, day: date) -> FormData:
    nights = form.get("nights") or "0"
    if not nights.isdecimal() or int(nights) > MAX_NIGHTS:
        raise ValueError(f"Počet nocí: zadaj číslo od 0 do {MAX_NIGHTS}.")
    back = day + timedelta(days=int(nights))

    def moment(on: date, key: str, label: str) -> str:
        return datetime.combine(on, _clock(form, key, label)).isoformat(timespec="minutes")
    values = {k: v for k, v in form.items() if k not in ROUTES} | {"starts_at": moment(day, "leaves_at", "Odchod"), "ends_at": moment(back, "returns_at", "Návrat"),
                               "fuel_source": "statistics"}
    if country := values["country"]:
        known = travel.COUNTRIES.get(country)
        currency = known.currency if known else "EUR"
        values |= {"stay_country": country, "stay_entered": moment(day, "border_out", "Odchod zo SR"), "stay_currency": currency,
                   "stay_rate": values["abroad_rate"] or (str(known.amount) if known else ""),
                   "stay_exchange": "" if currency == "EUR" else str(exchange_rates.for_trip(currency, day)),
                   "abroad_to": moment(back, "border_back", "Návrat do SR")}
    crew = values.pop("crew")
    return FormData([*((k, v) for k, v in values.items() if isinstance(v, str)), *(("crew", c) for c in crew)])


def _dates(form) -> tuple[list[date], list[Day]]:
    """Days for the trip and those left out because of a holiday."""
    first, last = (date.fromisoformat(_iso_date(form.get(k), label)) for k, label in (("first", "začiatku obdobia"), ("last", "konca obdobia")))
    if first > last:
        raise ValueError("Koniec obdobia musí byť po jeho začiatku.")
    if (last - first).days >= MAX_DAYS:
        raise ValueError("Obdobie môže mať najviac rok.")
    weekdays = {int(d) for d in form.getlist("weekdays") if d in tuple("0123456")}
    if not weekdays:
        raise ValueError("Dni v týždni: vyber aspoň jeden.")
    countries = [c for c in holidays.COUNTRIES if c in form.getlist("holidays")]
    days, free = [], []
    for day in (first + timedelta(days=n) for n in range((last - first).days + 1)):
        if day.weekday() not in weekdays:
            continue
        if names := [f"{holidays.name(c, day)} ({holidays.COUNTRIES[c]})" for c in countries if holidays.name(c, day)]:
            free.append(Day(day, skipped=", ".join(names)))
        else:
            days.append(day)
    return days, free


def _refuels(vehicle_id: str, waiting: list[Receipt]) -> list[Refuel]:
    """The oldest first. Of the waiting receipts only those that need no check and are not offered to a stored trip."""
    found = [Refuel(date.fromisoformat(r["fueled_on"]), r["price"], r["id"]) for r in reversed(travel.refuels()) if str(r["vehicle_id"]) == vehicle_id]
    private = {"transport": PRIVATE_CAR, "vehicle_id": vehicle_id}
    stored = {r["sha256"] for r in travel.rows("SELECT sha256 FROM travel_refuels")}  # also receipts that still suggest a trip
    found += [Refuel(date.fromisoformat(r.form["issued_on"]), r.form["refuel_price"], receipt=r) for r in waiting
              if r.form["kind"] == FUEL and r.row["sha256"] not in stored and receipts.without_trip(r) and _attachable(r, private)]
    return sorted(found, key=lambda r: r.day)


def last_refuels(vehicle_id: int, day: date) -> list[dict]:
    """For the form of one trip when the office has no price: the last refuelling and the last stored one, the better first.
    box: the field that chooses it."""
    found = [r for r in reversed(_refuels(str(vehicle_id), receipts.waiting())) if r.day <= day]
    best = found[:1]
    if best and not best[0].refuel_id:
        best += [r for r in found if r.refuel_id][:1]
    return [{"box": "receipts" if r.receipt else "refuels", "id": r.receipt.row["id"] if r.receipt else r.refuel_id,
             "label": f"{r.day:%d.%m.%Y} po {r.price.replace('.', ',')} €"} for r in best]


def _unagreed(vehicle_id: str, day: date) -> bool:
    """A missing date of the agreement is told once for the whole list."""
    agreed = next((v["agreed_on"] for v in travel.vehicles() if str(v["id"]) == str(vehicle_id)), "")
    return bool(agreed) and day.isoformat() < agreed


def _use_last_refuel(row: Day | Extra, refuels: list[Refuel]) -> bool:
    row.refuel = next((r for r in reversed(refuels) if r.day <= row.day), None)
    if row.refuel:
        row.price = row.refuel.price.replace(".", ",")
    return bool(row.refuel)


def _fill_prices(found: list[Day] | list[Extra], vehicle_id: str, source: str, waiting: list[Receipt]) -> None:
    if source == NO_PRICES:
        return
    refuels = _refuels(vehicle_id, waiting) if source != OFFICE else []
    if source == REFUELS:
        for row in found:
            if not _use_last_refuel(row, refuels):
                row.note = "Vozidlo nemá pred cestou žiadne tankovanie."
        return
    fuel, unavailable = _fuel(vehicle_id), ""
    for row in found:
        if not unavailable:
            try:
                fuel_prices.weeks(row.day.isocalendar().year)
            except fuel_prices.PriceError as e:
                unavailable = str(e)  # do not wait for the service again on every day
        if unavailable:
            row.note = "Ceny úradu sú nedostupné." if _use_last_refuel(row, refuels) else unavailable
            continue
        try:
            week = fuel_prices.on_day(fuel, row.day)
        except fuel_prices.PriceError as e:
            row.note = "Úrad cenu pre tento deň nemá." if _use_last_refuel(row, refuels) else str(e)
            continue
        row.price = week["chosen"]
        if not row.price:
            row.note = "Vyber cenu: " + ", ".join(f"{o['label']} {o['price']} €" for o in week["options"])


def _taken(values: FormData, whole_days: bool = False) -> str:
    """Another trip of the crew or of the vehicle at that time, or anytime on those days."""
    start, end = values["starts_at"], values["ends_at"]
    if whole_days:
        start, end = f"{start[:10]}T00:00", f"{end[:10]}T24:00"
    crew = values.getlist("crew")
    vehicle = values.get("vehicle_id") if values.get("transport") == PRIVATE_CAR else ""
    marks = ", ".join("?" * len(crew))
    found = travel.rows(
        f"SELECT t.destination, t.starts_at, t.ends_at FROM travel_trips t WHERE t.starts_at < ? AND t.ends_at > ? AND (t.vehicle_id = ? OR "
        f"t.id IN (SELECT trip_id FROM travel_crew WHERE person_id IN ({marks}))) ORDER BY t.starts_at LIMIT 1",
        (end, start, vehicle or None, *crew))
    return f"{'V ten deň' if whole_days else 'V tom čase'} už je cesta {found[0]['destination']}, {travel._span(found[0]['starts_at'], found[0]['ends_at'])}" if found else ""


def propose(form, source: str = AUTO, waiting: list[Receipt] | None = None) -> list[Day]:
    """All days with the reason for those that are left out. Raises ValueError when the settings are wrong.
    source: of the fuel prices, AUTO is the office and the last refuelling when it has no price."""
    days, found = _dates(form)
    closed = {r["month"] for r in travel.rows("SELECT month FROM travel_closed_months")}
    until, wrong, routes = "", [], {str(r["id"]): r for r in travel.routes()}
    for day in days:
        row = Day(day, values=_trip_values(form, day, routes))
        found.append(row)
        month = row.values["ends_at"][:7]
        if month in closed:
            row.skipped = f"Mesiac {travel.month_label(month)} je uzavretý"
            continue
        if row.values["starts_at"] < until:
            row.skipped = "Prekrýva sa s predchádzajúcou cestou v tomto zozname"
            continue
        if taken := _taken(row.values):
            row.skipped = taken
            continue
        try:
            travel.check(None, _priced(row.values, "1"))  # the price comes later
        except ValueError as e:
            row.skipped = str(e)
            wrong.append(row)
            continue
        until = row.values["ends_at"]
        row.other = _taken(row.values, whole_days=True)
    offered = [r for r in found if not r.skipped]
    by_vehicle: dict[str, list[Day]] = {}
    for row in offered:
        if row.vehicle_id:
            row.unagreed = _unagreed(row.vehicle_id, row.day)
            by_vehicle.setdefault(row.vehicle_id, []).append(row)
    if wrong and not offered:
        raise ValueError(wrong[0].skipped)  # the same for all, so a mistake in the settings
    for vehicle_id, mine in by_vehicle.items():
        _fill_prices(mine, vehicle_id, source, receipts.waiting() if waiting is None else waiting)
    return sorted(found, key=lambda r: r.day)


def _fuel(vehicle_id: str) -> str:
    return next(v["fuel"] for v in travel.vehicles() if str(v["id"]) == vehicle_id)


# ---------- waiting receipts ----------

def _attachable(receipt: Receipt, form) -> bool:
    """Can be added to the trip without asking the user."""
    f = receipt.form
    if receipt.notes:
        return False
    if f["kind"] != FUEL:
        return bool(f["amount"]) or f["kind"] == PROOF
    if form.get("transport") == PRIVATE_CAR:
        return f["vehicle_id"] == form.get("vehicle_id") and bool(f["refuel_quantity"] and f["refuel_price"])
    return form.get("transport") == logbook.COMPANY_CAR and f["vehicle_id"].startswith("car:") and bool(f["amount"])


def _add_receipts(row: Day, waiting: list[Receipt]) -> None:
    """Receipts from the time of the trip. One from another town means that the regular trip probably did not take place."""
    form = row.values
    first, last = row.values["starts_at"][:10], row.values["ends_at"][:10]
    mine = [r for r in waiting if first <= receipts.period(r)[0] and receipts.period(r)[1] <= last
            and r.form["person_id"] in ("", *form.getlist("crew"))]
    places = [p for r in mine if (p := receipts.elsewhere(r.found, r.form["kind"], form["origin"], form["destination"]))]
    if places:
        row.conflict = f"Bloček z iného miesta: {', '.join(dict.fromkeys(places))}"
        return
    proved = any(r.found.get("city") and not receipts.another_town(r.found, form["destination"]) for r in mine)
    if not proved:
        towns = [receipts.another_town(r.found, form["origin"], form["destination"]) for r in mine if r.form["kind"] == FUEL]
        row.fuel_town = ", ".join(dict.fromkeys(t for t in towns if t))
    private = form.get("transport") == PRIVATE_CAR
    row.late = receipts.hurry(mine, form["destination"], row.values["starts_at"], travel.whole_km(form, "km", "Kilometre") if private else 0)
    row.receipts = [r for r in mine if _attachable(r, form)]
    row.to_check = [r for r in mine if r not in row.receipts]
    if prices := [r.form["refuel_price"] for r in row.receipts if r.form["kind"] == FUEL and form.get("transport") == PRIVATE_CAR]:
        row.price, row.note, row.receipt_price, row.refuel = prices[0].replace(".", ","), "", True, None


def _extra(suggestion: Suggestion, form) -> Extra:
    """The proposal completed with the transport and the crew of the regular trip."""
    proposed, found = suggestion.values, suggestion.receipts
    ticket = any(r.form["kind"] == "ticket" for r in found)
    values = {"purpose": "", "km": "", "special_km": "0", "transport": ""} | proposed
    crew = {str(i) for i in suggestion.crew_ids}
    if not values["transport"] and not ticket:
        values |= {"transport": form["transport"], "vehicle_id": form.get("vehicle_id") or ""}
        crew |= set(form.getlist("crew"))
    values["km"], values["special_km"] = str(values["km"] or ""), str(values["special_km"] or "0")
    fuel = [r for r in found if r.form["kind"] == FUEL]
    private = values["transport"] == PRIVATE_CAR
    values["fuel_source"] = "receipt" if private and fuel else "statistics"
    extra = Extra(suggestion, values, sorted(crew or form.getlist("crew")), holidays.rest(suggestion.day, form.getlist("holidays")))
    if not values["transport"]:
        extra.problem = "Doprava nie je známa."
    elif values.get("country"):
        extra.problem = "Pri zahraničnej ceste doplň vstup do krajiny cez Upraviť podrobne."
    elif notes := [n for r in found for n in r.notes]:
        extra.problem = notes[0]
    elif private and any(r.form["vehicle_id"] != values["vehicle_id"] or not r.form["refuel_quantity"] or not r.form["refuel_price"] for r in fuel):
        extra.problem = "Pri tankovaní chýba vozidlo, množstvo alebo cena."
    elif any(not r.form["amount"] and r.form["kind"] != PROOF for r in found if not (private and r in fuel)):
        extra.problem = "Na bločku chýba suma."
    return extra


def overview(form, source: str = AUTO) -> Overview:
    """The days together with the waiting receipts. Raises ValueError when the settings are wrong."""
    waiting = receipts.waiting()
    days = propose(form, source, waiting)
    free = [r for r in waiting if receipts.without_trip(r)]
    for row in days:
        if not row.skipped:
            _add_receipts(row, free)
            # fuel from another town is offered also as a trip there
            free = [r for r in free if r not in row.receipts + row.to_check or row.fuel_town and r.form["kind"] == FUEL]
    first, last, crew = form["first"], form["last"], {int(c) for c in form.getlist("crew") if c.isdigit()}
    extras = [_extra(s, form) for s in receipts.suggestions(free, form["origin"])
              if first <= s.day.isoformat() <= last and (not s.crew_ids or s.crew_ids & crew)]
    regular = {r.row["id"] for d in days for r in d.receipts + d.to_check}
    for extra in extras:
        extra.unagreed = extra.private and _unagreed(extra.values["vehicle_id"], extra.day)
        extra.instead = any(r.row["id"] in regular for r in extra.suggestion.receipts)
    by_vehicle: dict[str, list[Extra]] = {}
    for extra in extras:
        if extra.needs_price and not extra.problem:
            by_vehicle.setdefault(extra.values["vehicle_id"], []).append(extra)
    for vehicle_id, rows in by_vehicle.items():
        _fill_prices(rows, vehicle_id, source, waiting)
    shown = {r.row["id"] for d in days for r in d.receipts + d.to_check} | {r.row["id"] for e in extras for r in e.suggestion.receipts}
    left = [r for r in waiting if r.row["id"] not in shown and (not r.form["issued_on"] or first <= r.form["issued_on"] <= last)]
    return Overview(days, extras, len(left))


def _same_price(one: str, other: str) -> bool:
    try:
        return dec(one) == dec(other)
    except ValueError:
        return False


def _chosen_refuel(row: Day | Extra, form, refuels: list[Refuel]) -> Refuel | None:
    """The refuelling the sent price is from, none when the user wrote another price. Raises ValueError when it has changed."""
    key = form.get(f"refuel_{row.id}") or ""
    if not key or not _same_price(form.get(f"price_{row.id}") or "", key.rpartition("|")[2]):
        return None
    if found := next((r for r in refuels if r.key == key and r.day <= row.day), None):
        return found
    raise ValueError(_CHANGED)


def keep_prices(found: Overview, form, loaded: bool) -> set[str]:
    """Put the prices from the form back to the list. loaded: the user asked for new ones, so only where there is none.
    Returns ids of the rows that had no price in the form."""
    waiting, refuels, empty = receipts.waiting(), {}, set()
    for row in [*found.days, *found.extras]:
        if isinstance(row, Day):
            vehicle_id, priced = row.vehicle_id, bool(row.vehicle_id) and not row.skipped and not row.receipt_price
        else:
            vehicle_id, priced = row.values.get("vehicle_id"), row.needs_price and not row.problem
        if not priced:
            continue
        price = (form.get(f"price_{row.id}") or "").strip()
        if not price:
            empty.add(row.id)
        elif not (loaded and row.price):
            if vehicle_id not in refuels:
                refuels[vehicle_id] = _refuels(vehicle_id, waiting)
            try:
                refuel = _chosen_refuel(row, form, refuels[vehicle_id])
            except ValueError:
                continue  # the receipt has changed, the new proposal is right
            row.price, row.refuel = price, refuel
    return empty


def _extra_form(extra: Extra, form) -> FormData:
    """As the form of a new trip from receipts, with what the user filled in."""
    def given(key):
        return (form.get(f"{key}_{extra.id}") or "").strip()
    values = extra.values | {"purpose": given("purpose"), "km": given("km") or extra.values["km"]}
    for key, clock in (("starts_at", "leaves"), ("ends_at", "returns")):
        try:
            values[key] = f"{values[key][:10]}T{time.fromisoformat(given(clock)).isoformat('minutes')}"
        except ValueError as e:
            raise ValueError("Zadaj čas odchodu a návratu.") from e
    if extra.needs_price:
        values["fuel_prices"] = given("price")
    return FormData([*values.items(), *(("crew", c) for c in extra.crew), *(("receipts", str(r.row["id"])) for r in extra.suggestion.receipts)])


def _priced(values: FormData, price: str) -> FormData:
    return FormData([*values.multi_items(), ("fuel_prices", price)])


def create(form) -> int:
    """Save the trips of the chosen days (`days`, with `price_<day>`) and those from receipts (`extras`) with their receipts.
    Nothing is saved when one of them or a receipt is wrong. Returns how many."""
    found = overview(form, NO_PRICES)  # they come from the form, so do not wait for the office
    wanted, wanted_extras = set(form.getlist("days")), set(form.getlist("extras"))
    chosen = [r for r in found.days if r.id in wanted]
    extras = [e for e in found.extras if e.id in wanted_extras]
    confirmations = [r for r in chosen if not r.skipped] + extras
    if len(extras) != len(wanted_extras) or any(r.version != form.get(f"seen_{r.id}", "") for r in confirmations):
        raise ValueError(_CHANGED)
    if not chosen and not extras:
        raise ValueError("Vyber aspoň jednu cestu.")
    if refused := next((r for r in chosen if r.skipped), None):
        raise ValueError(f"{refused.day:%d.%m.%Y}: {refused.skipped}.")
    trips, new_trips = [], []
    for row in chosen:
        purpose = form.get(f"purpose_{row.id}")  # not sent: as in the settings
        own = row.values if purpose is None else FormData([*((k, v) for k, v in row.values.multi_items() if k != "purpose"), ("purpose", purpose)])
        values = _priced(own, (row.price if row.receipt_price else form.get(f"price_{row.id}")) or "")
        try:
            travel.check(None, values)
        except ValueError as e:
            raise ValueError(f"{row.day:%d.%m.%Y}: {e}") from e
        trips.append((row, values))
    for extra in extras:
        try:
            if extra.problem:
                raise ValueError(extra.problem)
            values = _extra_form(extra, form)
            # the refuelling itself is stored by create_trip, only its price matters here
            travel.check(None, values if extra.needs_price or not extra.private else FormData(
                [*((k, v) for k, v in values.multi_items() if k != "fuel_source"), ("fuel_source", "statistics"), ("fuel_prices", "1")]))
            if taken := _taken(values):
                raise ValueError(f"{taken}.")
        except ValueError as e:
            raise ValueError(f"{extra.day:%d.%m.%Y}, {extra.values['destination']}: {e}") from e
        new_trips.append(values)
    waiting, used = receipts.waiting(), {}  # id of the day or of the trip from receipts: the refuelling its price is from
    for row in chosen + extras:
        if isinstance(row, Day):
            vehicle_id = "" if row.receipt_price else row.vehicle_id
        else:
            vehicle_id = row.values["vehicle_id"] if row.needs_price else ""
        if vehicle_id and (refuel := _chosen_refuel(row, form, _refuels(vehicle_id, waiting))):
            used[row.id] = refuel
    spans = sorted((v["starts_at"], v["ends_at"], v["destination"]) for v in [v for _, v in trips] + new_trips)
    for (_, end, one), (start, _, other) in zip(spans, spans[1:]):
        if start < end:
            raise ValueError(f"{date.fromisoformat(start[:10]):%d.%m.%Y}: cesty {one} a {other} sa prekrývajú. Nechaj označenú iba jednu.")
    with db.atomic():
        # A reread may have finished between the preview query and this write lock.
        selected = [r for d in chosen for r in d.receipts] + [r for e in extras for r in e.suggestion.receipts]
        selected += [r.receipt for r in used.values() if r.receipt]
        if selected:
            current = {r.row["id"]: r for r in receipts.waiting([r.row["id"] for r in selected])}
            for previous in selected:
                latest = current.get(previous.row["id"])
                if not latest or latest.row != previous.row or latest.form != previous.form:
                    raise ValueError(_CHANGED)
        priced = []
        for row, values in trips:
            if taken := _taken(values):
                raise ValueError(f"{row.day:%d.%m.%Y}: {taken}.")
            trip_id = str(travel.save(None, values))
            if row.id in used:
                priced.append((int(trip_id), used[row.id]))
            for r in row.receipts:
                try:
                    receipts.assign(r.row["id"], FormData([*((k, v) for k, v in r.form.items() if k not in ("trip_id", "refuel_trips")),
                                                           ("trip_id", trip_id), ("refuel_trips", trip_id)]))
                except ValueError as e:
                    raise ValueError(f"{r.form['note'] or r.row['filename']}: {e}") from e
        for extra, values in zip(extras, new_trips):
            if taken := _taken(values):
                raise ValueError(f"{taken}.")
            new_id = receipts.create_trip(values)
            if extra.id in used:
                priced.append((new_id, used[extra.id]))
        for new_id, refuel in priced:  # the last, one of the trips above may have stored the receipt already
            travel.use_refuel(new_id, refuel.refuel_id or receipts.store_refuel(refuel.receipt))
        if chosen:
            _remember(settings(form))
    return len(trips) + len(new_trips)


# ---------- settings for the next time ----------

def _remember(values: dict) -> None:
    """The last used is the first one. A changed detail of the same route on the same days replaces the older settings."""
    same = ("origin", "destination", "weekdays", "crew")
    with db.tx() as c:
        for r in c.execute("SELECT id, settings_json FROM travel_plans").fetchall():
            if all(json.loads(r["settings_json"])[k] == values[k] for k in same):
                c.execute("DELETE FROM travel_plans WHERE id = ?", (r["id"],))
        travel.insert(c, "travel_plans", {"settings_json": db.dumps(values)})


def plans() -> list[dict]:
    names = {str(p["id"]): p["name"] for p in travel.people()}
    found, routes = [], {str(r["id"]): r["destination"] for r in travel.routes()}
    for r in travel.rows("SELECT * FROM travel_plans ORDER BY id DESC"):
        values = json.loads(r["settings_json"])
        others = [routes[values[k]] for k in ROUTES if values.get(k) in routes]
        found.append({"id": r["id"], "settings": values, "destinations": list(dict.fromkeys([values["destination"], *others])), "days": ", ".join(WEEKDAYS[int(d)] for d in values["weekdays"]),
                      "crew": ", ".join(names[c] for c in values["crew"] if c in names)})
    return found


def delete(plan_id: int) -> None:
    travel.remove("travel_plans", plan_id, "")
