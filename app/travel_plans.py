"""Regular trips without documents: the same trip on chosen days of the week. The user first sees the days and
confirms those on which the trip took place, only then the trips are saved. The settings are kept for the next month."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from starlette.datastructures import FormData

from . import db, fuel_prices, holidays, travel
from .invoices import _iso_date
from .travel import PRIVATE_CAR

WEEKDAYS = ("pondelok", "utorok", "streda", "štvrtok", "piatok", "sobota", "nedeľa")
MAX_DAYS = 366
MAX_NIGHTS = 30
_TEXTS = ("origin", "destination", "purpose", "transport", "note", "vehicle_id", "km", "special_km", "trailer", "leaves_at", "returns_at",
          "nights", "foreign", "country", "abroad_rate", "pocket_percent", "border_out", "border_back")
_LISTS = ("crew", "weekdays", "holidays")


@dataclass
class Day:
    """One proposed trip."""
    day: date
    price: str = ""            # of the fuel, as it is shown in the field
    note: str = ""             # why the price is missing, what to choose from
    skipped: str = ""          # why the trip cannot be created
    values: FormData | None = field(default=None, repr=False)

    @property
    def id(self) -> str:
        return self.day.isoformat()

    @property
    def weekday(self) -> str:
        return WEEKDAYS[self.day.weekday()]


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
    if form.get("foreign") == "1":
        values |= {"abroad_from": moment(day, "border_out", "Odchod zo SR"), "abroad_to": moment(back, "border_back", "Návrat do SR")}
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


def _fill_prices(found: list[Day], fuel: str) -> None:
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
        _fill_prices(offered, next(v["fuel"] for v in travel.vehicles() if str(v["id"]) == form.get("vehicle_id")))
    return sorted(found, key=lambda r: r.day)


def _priced(values: FormData, price: str) -> FormData:
    return FormData([*values.multi_items(), ("fuel_prices", price)])


def create(form) -> int:
    """Save the trips of the chosen days (`days`, with `price_<day>`). Nothing is saved when one of them is wrong."""
    wanted = set(form.getlist("days"))
    chosen = [r for r in propose(form) if r.id in wanted]
    if not chosen:
        raise ValueError("Vyber aspoň jeden deň.")
    if refused := next((r for r in chosen if r.skipped), None):
        raise ValueError(f"{refused.day:%d.%m.%Y}: {refused.skipped}.")
    trips = []
    for row in chosen:
        values = _priced(row.values, form.get(f"price_{row.id}") or "")
        try:
            travel.check(None, values)
        except ValueError as e:
            raise ValueError(f"{row.day:%d.%m.%Y}: {e}") from e
        trips.append(values)
    # Price lookup in propose() must finish before taking the write lock.
    with db.atomic():
        for values in trips:
            if taken := _taken(values):
                raise ValueError(taken)
            travel.save(None, values)
        _remember(settings(form))
    return len(trips)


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
