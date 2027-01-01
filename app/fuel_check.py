"""Could the private vehicles have driven the trips of a year on the fuel that was bought? Only a hint for the user: receipts
can be missing and the fuel covers private rides too. It never blocks anything."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from . import receipts, travel
from . import travel_rules as rules
from .calc import dec

# Less is not worth a warning: the real consumption differs from the document, and a full tank lasts for hundreds of km.
TOLERANCE, TOLERANCE_KM = Decimal("0.2"), 500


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


def of_trips(trips: list[travel.Trip], person_id: int | None = None) -> list[FuelUse]:
    """person_id: only the vehicles of this person. Trips planned for later have no fuel yet, so they are left out."""
    today = date.today()
    by_vehicle: dict[int, list[travel.Trip]] = {}
    for trip in trips:
        if trip.vehicle_id and trip.km and trip.start.date() <= today and person_id in (None, trip.vehicle["person_id"]):
            by_vehicle.setdefault(trip.vehicle_id, []).append(trip)
    if not by_vehicle:
        return []
    fuel = [(str(r["vehicle_id"]), date.fromisoformat(r["fueled_on"]), dec(r["quantity"]), False) for r in travel.refuels()]
    stored = {r["sha256"] for r in travel.rows("SELECT sha256 FROM travel_refuels")}
    fuel += [(r.form["vehicle_id"], date.fromisoformat(r.form["issued_on"]), dec(r.form["refuel_quantity"]), True) for r in receipts.waiting()
             if r.form["kind"] == travel.FUEL and r.form["issued_on"] and r.form["refuel_quantity"] and not r.notes and r.row["sha256"] not in stored]
    found = []
    for vehicle_id, mine in by_vehicle.items():
        use = FuelUse(max(mine, key=lambda t: t.starts_at).vehicle, min(t.start for t in mine).date(), max(t.end for t in mine).date(),
                      sum(t.km for t in mine), sum((_needed(t) for t in mine), Decimal(0)), Decimal(0), 0)
        for owner, day, quantity, waiting in fuel:
            if owner == str(vehicle_id) and use.since <= day <= use.last:
                use.bought += quantity
                use.waiting += waiting
        found.append(use)
    return sorted(found, key=lambda u: (not u.short, u.vehicle["name"]))
