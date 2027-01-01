"""Could the private vehicles have driven the trips of a year on the fuel that was bought? Only a hint for the user: receipts
can be missing and the fuel covers private rides too. It never blocks anything.

The other way round, more fuel between two refuellings than the stored trips explain can remind the user of a trip that was
not written down. That is no proof of one, so only the user says where and when it was."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from . import holidays, receipts, travel
from . import travel_rules as rules
from .calc import dec

# Less is not worth a warning: the real consumption differs from the document, and a full tank lasts for hundreds of km.
TOLERANCE, TOLERANCE_KM = Decimal("0.2"), 500
MIN_SPARE_KM = 100  # less is within the error of the estimate


@dataclass
class FuelUse:
    """Trips of one vehicle and the fuel that could have been used for them."""
    vehicle: dict
    first: date          # of the trips
    last: date
    km: int
    needed: Decimal      # by the consumption in the vehicle document
    bought: Decimal
    waiting: int         # receipts counted in, though they are not assigned yet

    @property
    def unit(self) -> str:
        return rules.FUELS[self.vehicle["fuel"]][1]

    @property
    def since(self) -> date:
        """Fuel from the time before the first trip could still have been in the tank."""
        return self.first - timedelta(days=travel.REFUEL_DAYS)

    @property
    def enough_for(self) -> int:
        """km, in tens"""
        return int(self.km * self.bought / self.needed / 10) * 10

    @property
    def short(self) -> bool:
        return self.bought > 0 and self.km - self.enough_for > max(TOLERANCE_KM, self.enough_for * TOLERANCE)


def _needed(trip: travel.Trip) -> Decimal:
    """Without the legal increase, which is only for the compensation."""
    vehicle, norm = trip.vehicle, rules.NORMS[trip.vehicle["norm"]]
    usual = dec(vehicle["consumption"])
    special = dec(vehicle["consumption_special"]) if norm.own_figure else usual
    special_km = trip.special_km if norm.special else 0
    return ((trip.km - special_km) * usual + special_km * special) / 100


def _refuelled() -> list[tuple[str, date, Decimal, bool]]:
    """Vehicle, day, quantity and whether it is a waiting receipt, only those that need no check."""
    stored = {r["sha256"] for r in travel.rows("SELECT sha256 FROM travel_refuels")}
    return [(str(r["vehicle_id"]), date.fromisoformat(r["fueled_on"]), dec(r["quantity"]), False) for r in travel.refuels()] + [
        (r.form["vehicle_id"], date.fromisoformat(r.form["issued_on"]), dec(r.form["refuel_quantity"]), True) for r in receipts.waiting()
        if r.form["kind"] == travel.FUEL and r.form["issued_on"] and r.form["refuel_quantity"] and not r.notes and r.row["sha256"] not in stored]


def of_trips(trips: list[travel.Trip], person_id: int | None = None) -> list[FuelUse]:
    """person_id: only the vehicles of this person. Trips planned for later have no fuel yet, so they are left out."""
    today = date.today()
    by_vehicle: dict[int, list[travel.Trip]] = {}
    for trip in trips:
        if trip.vehicle_id and trip.km and trip.start.date() <= today and person_id in (None, trip.vehicle["person_id"]):
            by_vehicle.setdefault(trip.vehicle_id, []).append(trip)
    if not by_vehicle:
        return []
    fuel, found = _refuelled(), []
    for vehicle_id, mine in by_vehicle.items():
        use = FuelUse(max(mine, key=lambda t: t.starts_at).vehicle, min(t.start for t in mine).date(), max(t.end for t in mine).date(),
                      sum(t.km for t in mine), sum((_needed(t) for t in mine), Decimal(0)), Decimal(0), 0)
        for owner, day, quantity, waiting in fuel:
            if owner == str(vehicle_id) and use.since <= day <= use.last:
                use.bought += quantity
                use.waiting += waiting
        found.append(use)
    return sorted(found, key=lambda u: (not u.short, u.vehicle["name"]))


# ---------- trips that may have been forgotten ----------

@dataclass
class Gap:
    """Time between two refuellings with more fuel than the stored trips needed."""
    vehicle: dict
    first: date          # day of the previous refuelling
    last: date           # day of the next one, its quantity is what was used in the meantime when the tank was full both times
    quantity: Decimal
    km: int              # of the stored trips
    spare: int           # km, in tens
    free: list[date]     # working days without a trip
    routes: list[dict]   # frequent ones that fit in

    @property
    def unit(self) -> str:
        return rules.FUELS[self.vehicle["fuel"]][1]

    @property
    def enough_for(self) -> int:
        """km, in tens"""
        return int(self.quantity * 10 / dec(self.vehicle["consumption"])) * 10


def _trips_by_day(vehicle: dict) -> tuple[dict[date, tuple[Decimal, Decimal]], set[date]]:
    """km and fuel for every day with the vehicle, a longer trip is spread evenly. And the days when it or its owner was on any trip."""
    driven: dict[date, tuple[Decimal, Decimal]] = {}
    busy = set()
    for row in travel.rows("SELECT * FROM travel_trips WHERE vehicle_id = ? OR id IN (SELECT trip_id FROM travel_crew WHERE person_id = ?)",
                           (vehicle["id"], vehicle["person_id"])):
        trip = travel.Trip(row, [], [], [], {}, [])
        days = [trip.start.date() + timedelta(days=n) for n in range((trip.end.date() - trip.start.date()).days + 1)]
        busy.update(days)
        if trip.vehicle_id == vehicle["id"] and trip.km:
            for day in days:
                km, fuel = driven.get(day, (Decimal(0), Decimal(0)))
                driven[day] = km + Decimal(trip.km) / len(days), fuel + _needed(trip) / len(days)
    return driven, busy


def gaps(year: str, person_id: int | None = None) -> list[Gap]:
    """Those touching the year, the newest first. person_id: only the vehicles of this person.
    A trip on the day of a refuelling counts to the time before it. Days in closed months are left out, no trip can be added there."""
    closed = {r["month"] for r in travel.rows("SELECT month FROM travel_closed_months")}
    fuel, routes, found = _refuelled(), travel.routes(), []
    for vehicle in travel.vehicles():
        if person_id not in (None, vehicle["person_id"]):
            continue
        bought: dict[date, Decimal] = {}
        for owner, day, quantity, _ in fuel:
            if owner == str(vehicle["id"]) and day <= date.today():
                bought[day] = bought.get(day, Decimal(0)) + quantity
        refuelled = sorted(bought)
        if len(refuelled) < 2:
            continue
        driven, busy = _trips_by_day(vehicle)
        for first, last in zip(refuelled, refuelled[1:]):
            if not str(first.year) <= year <= str(last.year):
                continue
            days = [first + timedelta(days=n) for n in range(1, (last - first).days + 1)]
            free = [d for d in days if d not in busy and not holidays.rest(d) and d.isoformat()[:7] not in closed]
            mine = [driven[d] for d in days if d in driven]
            left = bought[last] - sum((f for _, f in mine), Decimal(0))
            spare = int(left * 10 / dec(vehicle["consumption"])) * 10
            if free and spare >= MIN_SPARE_KM:
                fitting = [r for r in routes if 0 < r["km"] <= spare and r["vehicle_id"] in (None, vehicle["id"])]
                found.append(Gap(vehicle, first, last, bought[last], round(sum((k for k, _ in mine), Decimal(0))), spare, free, fitting))
    return sorted(found, key=lambda g: (g.last, g.first), reverse=True)
