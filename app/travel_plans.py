"""Regular trips without documents: the same trip on chosen days of the week. The user first sees the days and
confirms those on which the trip took place, only then the trips are saved. The settings are kept for the next month.

The waiting receipts (app/receipts.py) are shown with the days they prove. Those from other days or places are offered
as further trips in the same list."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from starlette.datastructures import FormData

from . import db, exchange_rates, fuel_prices, holidays, logbook, receipts, travel
from .invoices import _iso_date
from .receipts import Receipt, Suggestion
from .travel import FUEL, PRIVATE_CAR, PROOF

WEEKDAYS = ("pondelok", "utorok", "streda", "štvrtok", "piatok", "sobota", "nedeľa")
MAX_DAYS = 366
MAX_NIGHTS = 30
_TEXTS = ("origin", "destination", "purpose", "transport", "note", "vehicle_id", "km", "special_km", "trailer", "leaves_at", "returns_at",
          "nights", "country", "abroad_rate", "pocket_percent", "border_out", "border_back")
_LISTS = ("crew", "weekdays", "holidays")


def _receipt_version(items: list[Receipt]) -> str:
    """A second reading can change the amount or payer without changing the receipt ID."""
    if not items:
        return ""
    data = json.dumps([(r.row, r.form) for r in items], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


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
    receipt_price: bool = False

    @property
    def id(self) -> str:
        return self.day.isoformat()

    @property
    def weekday(self) -> str:
        return WEEKDAYS[self.day.weekday()]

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
    def private(self) -> bool:
        return self.values["transport"] == PRIVATE_CAR

    @property
    def needs_price(self) -> bool:
        return self.private and self.values["fuel_source"] == "statistics"

    @property
    def complete(self) -> bool:
        """Can be marked without asking the user for anything."""
        return not (self.problem or self.rest) and bool(self.values["purpose"] and (self.values["km"] or not self.private)
                                                        and (self.price or not self.needs_price))


@dataclass
class Overview:
    days: list[Day]
    extras: list[Extra] = field(default_factory=list)
    left: int = 0  # other waiting receipts of the period and those without a day

    @property
    def with_receipts(self) -> bool:
        return bool(self.extras or self.left or any(d.receipts or d.to_check for d in self.days))


def settings(form) -> dict:
    """Everything except the period, as it is stored."""
    return {k: (form.get(k) or "").strip() for k in _TEXTS} | {k: sorted(set(form.getlist(k))) for k in _LISTS}


def fingerprint(form) -> str:
    """Tells whether the days on the screen still belong to the settings."""
    return db.dumps(settings(form) | {k: form.get(k) or "" for k in ("first", "last")})


def _clock(form, key: str, label: str) -> time:
    try:
        return time.fromisoformat(form.get(key) or "").replace(second=0, microsecond=0, tzinfo=None)
    except ValueError as e:
        raise ValueError(f"{label}: zadaj čas.") from e


def _trip_values(form, day: date) -> FormData:
    """The day as the form of a single trip."""
    nights = form.get("nights") or "0"
    if not nights.isdecimal() or int(nights) > MAX_NIGHTS:
        raise ValueError(f"Počet nocí: zadaj číslo od 0 do {MAX_NIGHTS}.")
    back = day + timedelta(days=int(nights))

    def moment(on: date, key: str, label: str) -> str:
        return datetime.combine(on, _clock(form, key, label)).isoformat(timespec="minutes")
    values = settings(form) | {"starts_at": moment(day, "leaves_at", "Odchod"), "ends_at": moment(back, "returns_at", "Návrat"),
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


def _fill_prices(found: list[Day] | list[Extra], fuel: str) -> None:
    unavailable = ""
    for row in found:
        if unavailable:
            row.note = unavailable
            continue
        try:
            fuel_prices.weeks(row.day.isocalendar().year)
        except fuel_prices.PriceError as e:
            row.note = unavailable = str(e)  # do not wait for the service again on every day
            continue
        try:
            week = fuel_prices.on_day(fuel, row.day)
        except fuel_prices.PriceError as e:
            row.note = str(e)
            continue
        row.price = week["chosen"]
        if not row.price:
            row.note = "Vyber cenu: " + ", ".join(f"{o['label']} {o['price']} €" for o in week["options"])


def _taken(values: FormData) -> str:
    """Another trip of the crew or of the vehicle at that time."""
    crew = values.getlist("crew")
    vehicle = values.get("vehicle_id") if values.get("transport") == PRIVATE_CAR else ""
    marks = ", ".join("?" * len(crew))
    found = travel.rows(
        f"SELECT t.destination, t.starts_at, t.ends_at FROM travel_trips t WHERE t.starts_at < ? AND t.ends_at > ? AND (t.vehicle_id = ? OR "
        f"t.id IN (SELECT trip_id FROM travel_crew WHERE person_id IN ({marks}))) ORDER BY t.starts_at LIMIT 1",
        (values["ends_at"], values["starts_at"], vehicle or None, *crew))
    return f"V tom čase už je cesta {found[0]['destination']}, {travel._span(found[0]['starts_at'], found[0]['ends_at'])}" if found else ""


def propose(form) -> list[Day]:
    """All days with the reason for those that are left out. Raises ValueError when the settings are wrong."""
    days, found = _dates(form)
    closed = {r["month"] for r in travel.rows("SELECT month FROM travel_closed_months")}
    until, wrong = "", []
    for day in days:
        row = Day(day, values=_trip_values(form, day))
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
    offered = [r for r in found if not r.skipped]
    if wrong and not offered:
        raise ValueError(wrong[0].skipped)  # the same for all, so a mistake in the settings
    if offered and form.get("transport") == PRIVATE_CAR:
        _fill_prices(offered, _fuel(form.get("vehicle_id")))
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


def _add_receipts(row: Day, waiting: list[Receipt], form) -> None:
    """Receipts from the time of the trip. One from another town means that the regular trip probably did not take place."""
    first, last = row.values["starts_at"][:10], row.values["ends_at"][:10]
    mine = [r for r in waiting if first <= receipts.period(r)[0] and receipts.period(r)[1] <= last
            and r.form["person_id"] in ("", *form.getlist("crew"))]
    places = [p for r in mine if (p := receipts.elsewhere(r.found, r.form["kind"], form["origin"], form["destination"]))]
    if places:
        row.conflict = f"Bloček z iného miesta: {', '.join(dict.fromkeys(places))}"
        return
    row.receipts = [r for r in mine if _attachable(r, form)]
    row.to_check = [r for r in mine if r not in row.receipts]
    if prices := [r.form["refuel_price"] for r in row.receipts if r.form["kind"] == FUEL and form.get("transport") == PRIVATE_CAR]:
        row.price, row.note, row.receipt_price = prices[0].replace(".", ","), "", True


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


def overview(form) -> Overview:
    """The days together with the waiting receipts. Raises ValueError when the settings are wrong."""
    days = propose(form)
    waiting = receipts.waiting()
    free = [r for r in waiting if receipts.without_trip(r)]
    for row in days:
        if not row.skipped:
            _add_receipts(row, free, form)
            free = [r for r in free if r not in row.receipts and r not in row.to_check]
    first, last, crew = form["first"], form["last"], {int(c) for c in form.getlist("crew") if c.isdigit()}
    extras = [_extra(s, form) for s in receipts.suggestions(free, form["origin"])
              if first <= s.day.isoformat() <= last and (not s.crew_ids or s.crew_ids & crew)]
    by_vehicle: dict[str, list[Extra]] = {}
    for extra in extras:
        if extra.needs_price and not extra.problem:
            by_vehicle.setdefault(extra.values["vehicle_id"], []).append(extra)
    for vehicle_id, rows in by_vehicle.items():
        _fill_prices(rows, _fuel(vehicle_id))
    shown = {r.row["id"] for d in days for r in d.receipts + d.to_check} | {r.row["id"] for e in extras for r in e.suggestion.receipts}
    left = [r for r in waiting if r.row["id"] not in shown and (not r.form["issued_on"] or first <= r.form["issued_on"] <= last)]
    return Overview(days, extras, len(left))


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
    found = overview(form)
    wanted, wanted_extras = set(form.getlist("days")), set(form.getlist("extras"))
    chosen = [r for r in found.days if r.id in wanted]
    extras = [e for e in found.extras if e.id in wanted_extras]
    changed = "Bločky sa medzitým zmenili. Skontroluj zoznam znova."
    confirmations = [r for r in chosen if not r.skipped] + extras
    if len(extras) != len(wanted_extras) or any(r.version != form.get(f"seen_{r.id}", "") for r in confirmations):
        raise ValueError(changed)
    if not chosen and not extras:
        raise ValueError("Vyber aspoň jednu cestu.")
    if refused := next((r for r in chosen if r.skipped), None):
        raise ValueError(f"{refused.day:%d.%m.%Y}: {refused.skipped}.")
    trips, new_trips = [], []
    for row in chosen:
        values = _priced(row.values, (row.price if row.receipt_price else form.get(f"price_{row.id}")) or "")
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
    spans = sorted((v["starts_at"], v["ends_at"], v["destination"]) for v in [v for _, v in trips] + new_trips)
    for (_, end, one), (start, _, other) in zip(spans, spans[1:]):
        if start < end:
            raise ValueError(f"{date.fromisoformat(start[:10]):%d.%m.%Y}: cesty {one} a {other} sa prekrývajú. Nechaj označenú iba jednu.")
    # Price lookup in overview() must finish before taking the write lock.
    with db.atomic():
        # A reread may have finished between the preview query and this write lock.
        selected = [r for d in chosen for r in d.receipts] + [r for e in extras for r in e.suggestion.receipts]
        if selected:
            current = {r.row["id"]: r for r in receipts.waiting([r.row["id"] for r in selected])}
            for previous in selected:
                latest = current.get(previous.row["id"])
                if not latest or latest.row != previous.row or latest.form != previous.form:
                    raise ValueError(changed)
        for row, values in trips:
            if taken := _taken(values):
                raise ValueError(f"{row.day:%d.%m.%Y}: {taken}.")
            trip_id = str(travel.save(None, values))
            for r in row.receipts:
                try:
                    receipts.assign(r.row["id"], FormData([*((k, v) for k, v in r.form.items() if k not in ("trip_id", "refuel_trips")),
                                                           ("trip_id", trip_id), ("refuel_trips", trip_id)]))
                except ValueError as e:
                    raise ValueError(f"{r.form['note'] or r.row['filename']}: {e}") from e
        for values in new_trips:
            if taken := _taken(values):
                raise ValueError(f"{taken}.")
            receipts.create_trip(values)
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
    found = []
    for r in travel.rows("SELECT * FROM travel_plans ORDER BY id DESC"):
        values = json.loads(r["settings_json"])
        found.append({"id": r["id"], "settings": values, "days": ", ".join(WEEKDAYS[int(d)] for d in values["weekdays"]),
                      "crew": ", ".join(names[c] for c in values["crew"] if c in names)})
    return found


def delete(plan_id: int) -> None:
    travel.remove("travel_plans", plan_id, "")
