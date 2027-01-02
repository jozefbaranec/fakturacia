"""A few different trips confirmed at once, as they were read from the user's text (app/travel_prompt.py). Every trip has the
settings of a regular trip (app/travel_plans.py) for one day, in the form with its number: `purpose_2` belongs to the second one."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from starlette.datastructures import FormData

from . import db, holidays, receipts, travel, travel_plans
from .travel_plans import NO_PRICES, Day

_KEYS = ("first", *travel_plans._TEXTS)
_PRICE = ("price", "refuel", "priced", "ready")  # not a part of the settings


@dataclass
class Row(Day):
    """One trip of the list."""
    number: str = ""
    settings: FormData = field(default_factory=FormData, repr=False)
    problem: str = ""     # what has to be filled in or corrected first

    @property
    def id(self) -> str:
        return self.number

    @property
    def rest(self) -> str:
        """Only told, the user has named the day."""
        return holidays.rest(self.day)

    @property
    def priced(self) -> str:
        """What the price is valid for."""
        return f"{self.vehicle_id}|{self.day}" if self.vehicle_id else ""

    @property
    def sure(self) -> bool:
        return not (self.problem or self.other or self.unagreed) and bool(self.price or not self.vehicle_id)


def trips(form) -> list[tuple[str, FormData]]:
    """Numbers of the trips and their settings."""
    numbers = [n for n in dict.fromkeys(form.getlist("trip")) if n.isdecimal()]
    return [(n, FormData([*((k, str(form.get(f"{k}_{n}") or "")) for k in _KEYS), *(("crew", c) for c in form.getlist(f"crew_{n}"))])) for n in numbers]


def compose(plans: list[dict], continued: list[int], current: FormData | None) -> FormData:
    """The form of the list. continued: numbers of the current trips, from 1. They keep the price and the user's mark."""
    before = [n for n, _ in trips(current)] if current else []
    found = []
    for number, (values, old) in enumerate(zip(plans, continued), 1):
        found += [("trip", str(number)), *((f"{k}_{number}", str(values.get(k) or "")) for k in _KEYS), *((f"crew_{number}", c) for c in values["crew"])]
        if old and old <= len(before):
            found += [(f"{k}_{number}", current.get(f"{k}_{before[old - 1]}") or "") for k in _PRICE]
            if before[old - 1] in current.getlist("chosen"):
                found.append(("chosen", str(number)))
    return FormData(found)


def _other_price(row: Row, form) -> bool:
    return bool(row.vehicle_id) and form.get(f"priced_{row.id}") != row.priced


def rows(form, source: str = travel_plans.AUTO) -> list[Row]:
    """All trips of the form with what is wrong about them. A price stays when it is of the same day and vehicle."""
    found, by_vehicle, waiting = [], {}, receipts.waiting()
    for number, settings in trips(form):
        row = Row(date.today(), number=number, settings=settings)
        found.append(row)
        try:
            row.day = date.fromisoformat(settings["first"])
        except ValueError:
            row.problem = "Zadaj deň cesty."
            continue
        try:
            row.values = travel_plans._values_of(travel_plans.settings(settings), row.day)
            if row.values["transport"] == travel.PRIVATE_CAR:  # a vehicle that is not known has no price
                by_vehicle.setdefault(row.values["vehicle_id"], []).append(row)
            travel.check(None, travel_plans._priced(row.values, "1"))  # the price comes later
        except ValueError as e:
            row.problem = str(e)
            continue
        if taken := travel_plans._taken(row.values):
            row.problem = f"{taken}."
            continue
        row.other = travel_plans._taken(row.values, whole_days=True)
        if any(o.values and o.values["starts_at"] < row.values["ends_at"] and row.values["starts_at"] < o.values["ends_at"] for o in found[:-1]):
            row.other = "Prekrýva sa s inou cestou v tomto zozname"
        row.unagreed = bool(row.vehicle_id) and travel_plans._unagreed(row.vehicle_id, row.day)
    known = {str(v["id"]) for v in travel.vehicles()}
    for vehicle_id, mine in by_vehicle.items():
        if vehicle_id not in known:
            continue
        refuels, empty = travel_plans._refuels(vehicle_id, waiting), []
        for row in mine:
            price = (form.get(f"price_{row.id}") or "").strip()
            try:
                if not price or _other_price(row, form) or source not in (travel_plans.AUTO, NO_PRICES):
                    raise ValueError
                row.refuel, row.price = travel_plans._chosen_refuel(row, form, refuels), price
            except ValueError:
                empty.append(row)
        travel_plans._fill_prices(empty, vehicle_id, source, waiting)
    return found


def marked(found: list[Row], form) -> set[str]:
    """Trips to mark. One the user has unmarked stays so, one that could not be marked before can be now."""
    chosen = set(form.getlist("chosen"))
    return {r.id for r in found if not r.problem and (r.id in chosen or r.sure and form.get(f"ready_{r.id}") != "1")}


def create(form) -> list[int]:
    """Save the marked trips, or none of them when one is wrong. Returns their ids."""
    wanted = set(form.getlist("chosen"))
    chosen = [r for r in rows(form, NO_PRICES) if r.id in wanted]
    if not chosen:
        raise ValueError("Vyber aspoň jednu cestu.")
    saved = []

    def label(row):
        return f"{row.day:%d.%m.%Y}, {row.settings['destination']}"
    for row in chosen:
        if row.problem:
            raise ValueError(f"{label(row)}: {row.problem}")
        if _other_price(row, form):
            raise ValueError(f"{label(row)}: zmenil sa deň alebo vozidlo. Skontroluj cenu paliva a potvrď cesty znova.")
    with db.atomic():
        waiting = receipts.waiting()  # they could have changed since the list was shown
        used = {r.id: travel_plans._chosen_refuel(r, form, travel_plans._refuels(r.vehicle_id, waiting)) for r in chosen if r.vehicle_id}
        for row in chosen:
            if taken := travel_plans._taken(row.values):
                raise ValueError(f"{label(row)}: {taken}.")
            try:
                saved.append(travel.save(None, travel_plans._priced(row.values, form.get(f"price_{row.id}") or "")))
            except ValueError as e:
                raise ValueError(f"{label(row)}: {e}") from e
        for trip_id, row in zip(saved, chosen):
            if refuel := used.get(row.id):
                travel.use_refuel(trip_id, refuel.refuel_id or receipts.store_refuel(refuel.receipt))
    return saved
