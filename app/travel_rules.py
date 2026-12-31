"""Travel reimbursements under the Slovak Act 283/2002 Z. z. (wording in force since 1 November 2025).
Pure calculation, nothing here reads the database.

Times are local Slovak times. The day of the clock change is counted as 24 hours."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_CEILING, Decimal

from .calc import CENT, dec, fmt_num

ZERO = Decimal("0.00")


def up(amount: Decimal) -> Decimal:
    """The act rounds up to the next cent (§ 5 ods. 10, § 7 ods. 11, § 36 ods. 13)."""
    return amount.quantize(CENT, rounding=ROUND_CEILING)


@dataclass(frozen=True)
class Rates:
    """Valid from the day until the next ones. meals: 5–12, over 12–18 and over 18 hours."""
    valid_from: str
    meals: tuple[Decimal, Decimal, Decimal]
    car: Decimal         # basic compensation per km
    motorcycle: Decimal  # also three- and four-wheelers
    source: str
    id: int | None = None  # entered by the user


def _rates(valid_from: str, meals: str, car: str, motorcycle: str, source: str) -> Rates:
    a, b, c = (Decimal(m) for m in meals.split())
    return Rates(valid_from, (a, b, c), Decimal(car), Decimal(motorcycle), source)


# Older trips are refused: a wrong rate would be worse than none.
PUBLISHED = [
    _rates("2025-12-01", "9.30 13.80 20.60", "0.296", "0.085", "280/2025 Z. z. a 97/2025 Z. z."),
    _rates("2026-01-01", "9.30 13.80 20.60", "0.313", "0.090", "280/2025 Z. z. a 340/2025 Z. z."),
    _rates("2026-12-01", "9.80 14.60 21.70", "0.313", "0.090", "255/2026 Z. z. a 340/2025 Z. z."),
]


def rates_on(day: str, rates: list[Rates]) -> Rates:
    valid = [r for r in rates if r.valid_from <= day]
    if not valid:
        first = date.fromisoformat(min(r.valid_from for r in rates))
        raise ValueError(f"Sadzby pre cesty pred {first:%d.%m.%Y} aplikácia nemá.")
    return max(valid, key=lambda r: r.valid_from)


# ---------- meal allowance ----------

BREAKFAST, LUNCH, DINNER = "breakfast", "lunch", "dinner"
MEALS = {BREAKFAST: "raňajky", LUNCH: "obed", DINNER: "večera"}
_REDUCTION = {BREAKFAST: Decimal("0.25"), LUNCH: Decimal("0.40"), DINNER: Decimal("0.35")}  # § 5 ods. 6, § 13 ods. 7


@dataclass(frozen=True)
class Stay:
    """In one country until the start of the next one."""
    country: str
    start: datetime  # crossing of the border or departure of the plane (§ 13 ods. 5, § 16)
    rate: Decimal    # EUR a day


@dataclass(frozen=True)
class Abroad:
    """Part of the trip outside Slovakia (§ 13)."""
    stays: tuple[Stay, ...]  # in order
    end: datetime
    pocket_percent: Decimal = Decimal(0)  # vreckové, at most 40 % (§ 14)

    @property
    def start(self) -> datetime:
        return self.stays[0].start

    def decisive(self, day: date) -> Stay | None:
        """The country with the most hours that day, of equal ones the better for the traveller (§ 13 ods. 5)."""
        spent: dict[str, int] = {}
        stays = {}
        for stay, end in zip(self.stays, [*(s.start for s in self.stays[1:]), self.end]):
            if seconds := _seconds(stay.start, end, day):
                spent[stay.country] = spent.get(stay.country, 0) + seconds
                stays[stay.country] = stay
        return stays[max(spent, key=lambda c: (spent[c], stays[c].rate))] if spent else None


def in_eur(rate: Decimal, exchange: Decimal) -> Decimal:
    """exchange: units of the currency for 1 EUR. Rounded up to four decimals, so that the statement can be checked by hand."""
    return rate if exchange == 1 else (rate / exchange).quantize(Decimal("0.0001"), rounding=ROUND_CEILING)


@dataclass(frozen=True)
class Day:
    day: date
    hours: Decimal          # in Slovakia
    hours_abroad: Decimal
    meals: Decimal          # domestic allowance in EUR
    meals_abroad: Decimal
    pocket: Decimal
    country: str = ""       # whose rate was used

    @property
    def total(self) -> Decimal:
        return self.meals + self.meals_abroad + self.pocket


def days_between(start: datetime, end: datetime) -> list[date]:
    """Calendar days touched by the trip. One ending at midnight does not touch the next day."""
    last = (end - timedelta(microseconds=1)).date() if end > start else start.date()
    return [start.date() + timedelta(days=n) for n in range((last - start.date()).days + 1)]


def _seconds(start: datetime, end: datetime, day: date) -> int:
    midnight = datetime.combine(day, time())
    return max(0, int((min(end, midnight + timedelta(days=1)) - max(start, midnight)).total_seconds()))


def _hours(seconds: int) -> Decimal:
    return Decimal(seconds) / 3600


def _domestic(hours: Decimal, rates: Rates) -> Decimal:
    if hours < 5:
        return ZERO
    return rates.meals[0 if hours <= 12 else 1 if hours <= 18 else 2]


def _foreign(hours: Decimal, rate: Decimal) -> Decimal:
    if hours <= 0:
        return ZERO
    return rate * (Decimal("0.25") if hours <= 6 else Decimal("0.50") if hours <= 12 else Decimal(1))


def allowance(start: datetime, end: datetime, rates: list[Rates], *, abroad: Abroad | None = None,
              free_meals: dict[date, set[str]] | None = None, daily_rounding: bool = False) -> list[Day]:
    """Free meals reduce the allowance by a part of the highest one, whatever the hours were. On a day with
    both allowances they reduce the foreign one."""
    found = []
    for day in days_between(start, end):
        whole, away = _seconds(start, end, day), _seconds(abroad.start, abroad.end, day) if abroad else 0
        # Subtract whole seconds: rounded hours may turn exactly 5 into 4.999…
        inside, outside = _hours(whole - away), _hours(away)
        if daily_rounding:
            inside = _hours(whole) - outside
        current = rates_on(day.isoformat(), rates)
        domestic = _domestic(inside, current)
        stay = abroad.decisive(day) if abroad else None
        foreign = _foreign(outside, stay.rate) if stay else ZERO
        # Keep fractions of a cent until settlement per person and trip (§ 36 ods. 13).
        # Only previously closed months from schema 13 used daily rounding, and the hours above.
        if daily_rounding:
            foreign = up(foreign)
        pocket = foreign * abroad.pocket_percent / 100 if abroad else ZERO
        part = sum((_REDUCTION[m] for m in (free_meals or {}).get(day, ())), Decimal(0))
        if foreign:
            foreign = max(ZERO, foreign - part * stay.rate)
        elif domestic:
            domestic = max(ZERO, up(domestic - part * current.meals[2]))
        if daily_rounding:
            foreign, pocket = up(foreign), up(pocket)
        found.append(Day(day, inside, outside, domestic, foreign, pocket, stay.country if stay else ""))
    return found


# ---------- private vehicle (§ 7) ----------

CAR, MOTORCYCLE = "car", "motorcycle"
VEHICLE_KINDS = {CAR: "Osobné auto", MOTORCYCLE: "Motocykel, trojkolka alebo štvorkolka"}

# fuel: label, unit
FUELS = {
    "petrol": ("Benzín", "l"),
    "diesel": ("Nafta", "l"),
    "lpg": ("LPG", "l"),
    "cng": ("CNG", "kg"),
    "electricity": ("Elektrina", "kWh"),
}


@dataclass(frozen=True)
class Norm:
    """How the consumption in the vehicle document is raised (§ 7 ods. 6). special: the part of the
    trip with a different increase, in town or on motorways."""
    label: str
    factor: Decimal
    special: str = ""
    special_factor: Decimal = Decimal(1)
    own_figure: bool = False  # the document has a separate consumption for the special part


NORMS = {
    "single": Norm("Jeden údaj bez členenia na cykly (napr. WLTP): +10 %, v meste +20 %", Decimal("1.1"), "v meste", Decimal("1.2")),
    "cycles": Norm("Mestský, mimomestský a kombinovaný cyklus: kombinovaný +10 %", Decimal("1.1")),
    "ece": Norm("Predpis EHK (90, 120 a mesto): priemer +10 %, v meste mestská +10 %", Decimal("1.1"), "v meste",
                Decimal("1.1"), own_figure=True),
    "stn": Norm("Iba slovenská technická norma: +10 %, v meste +40 %", Decimal("1.1"), "v meste", Decimal("1.4")),
    "electric": Norm("Elektromobil: +10 %, na diaľnici +20 %", Decimal("1.1"), "po diaľnici", Decimal("1.2")),
    "agreed": Norm("Preukázaná inak alebo dohodnutá (§ 7 ods. 7 až 10): bez zvýšenia", Decimal(1)),
}


@dataclass(frozen=True)
class Drive:
    km: int
    rate: Decimal
    basic: Decimal
    price: Decimal
    fuel: Decimal
    formula: str

    @property
    def total(self) -> Decimal:
        return self.basic + self.fuel


def whole_km(km: Decimal) -> int:
    """Every started kilometre counts."""
    return int(km.to_integral_value(rounding=ROUND_CEILING))


def drive(vehicle: dict, *, day: str, km: int, special_km: int, prices: list[Decimal], trailer: bool,
          rates: list[Rates], legacy: bool = False) -> Drive:
    """vehicle: the kind, fuel, norm, consumption and consumption_special from travel_vehicles.
    legacy: as in the months closed with schema 13, from the rounded average price."""
    norm = NORMS[vehicle["norm"]]
    current = rates_on(day, rates)
    rate = current.car if vehicle["kind"] == CAR else current.motorcycle
    if trailer:
        rate *= Decimal("1.15")
    price = sum(prices) / len(prices)
    special_km = special_km if norm.special else 0
    consumption = dec(vehicle["consumption"])
    special = dec(vehicle["consumption_special"]) if norm.own_figure else consumption
    unit = FUELS[vehicle["fuel"]][1]
    parts = [(km - special_km, consumption, norm.factor, ""), (special_km, special, norm.special_factor, f" {norm.special}")]
    formula = " + ".join(f"{n} km{where} × {fmt_num(c)} {unit}/100 km × {fmt_num(f)}" for n, c, f, where in parts if n)
    used = sum((n * c * f / 100 for n, c, f, _ in parts), Decimal(0))
    shown = fmt_num(price.quantize(Decimal("0.0001")))
    # Divided last, a rounded average of three prices could add a cent.
    fuel = used * price if legacy else used * sum(prices) / len(prices)
    return Drive(km, rate, up(km * rate), price, up(fuel),
                 f"({formula}) × {shown} €/{unit}")
