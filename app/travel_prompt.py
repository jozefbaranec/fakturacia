"""Trips described in the user's own words. The user's AI (app/ai.py) only turns the text into the settings of
app/travel_plans.py, also a single trip or a few different ones (app/travel_batch.py) are read as settings for one day. What the text does not say comes from the last used settings or the frequent route, never from AI.
The days, prices and the confirmation by the user are the same as when the form is filled in by hand.

A further text changes the form as it is on the screen, with everything the user has changed by hand in the meantime."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time
from urllib.parse import parse_qsl

from starlette.datastructures import FormData

from . import ai, holidays, logbook, places, travel, travel_plans
from .calc import fmt_num
from .receipts import _nullable, _number, _plain
from .travel import PRIVATE_CAR

MAX_LENGTH = 1000
MAX_EARLIER = 10  # texts sent again with a further one
_PRICES = {"default": travel_plans.AUTO, "statistical_office": travel_plans.OFFICE, "last_refuelling": travel_plans.REFUELS}
_ASSUMED = {"first": "začiatok obdobia", "last": "koniec obdobia", "leaves_at": "čas odchodu", "returns_at": "čas návratu"}

_PROPERTIES = {
    "route": _nullable("id of the frequent route the request means."),
    "origin": _nullable("Town where the trip starts, in the basic form of its name."),
    "destination": _nullable("Town where the trip goes, in the basic form of its name."),
    "weekdays": {"type": "array", "items": {"type": "integer", "enum": list(range(7))},
                 "description": "Days of the week of the trips, 0 is Monday and 6 is Sunday. For a single day the weekday of that date."},
    "first": _nullable("First day of the period, YYYY-MM-DD. For a single day that day."),
    "last": _nullable("Last day of the period, YYYY-MM-DD, including it. For a single day that day."),
    "leaves_at": _nullable("Time of departure, HH:MM."),
    "returns_at": _nullable("Time of return, HH:MM."),
    "nights": _nullable("Number of nights of one trip, when it takes more days."),
    "purpose": _nullable("Purpose of the trip, in the words of the request."),
    "transport": {"anyOf": [{"type": "string", "enum": list(travel.TRANSPORT)}, {"type": "null"}],
                  "description": "private_car belongs to a person, company_car to the company."},
    "vehicle": _nullable("id of the private vehicle the request means."),
    "crew": {"type": "array", "items": {"type": "string"}, "description": "ids of the people the request names."},
    "km": _nullable("Kilometres of one trip there and back, only when the request states them."),
    "holidays": {"type": "array", "items": {"type": "string", "enum": list(holidays.COUNTRIES)},
                 "description": "Countries whose public holidays are left out. Slovakia (sk) unless the request says otherwise."},
    "fuel_price": {"type": "string", "enum": list(_PRICES),
                   "description": "default: the statistical office and the last refuelling before the trip when it has no price."},
    "left_out": {"type": "array", "description": "Days or periods inside of the whole period without trips. A single day has the same first and last.",
                 "items": {"type": "object", "required": ["first", "last"], "additionalProperties": False, "properties": {
                     "first": {"type": "string", "description": "YYYY-MM-DD"}, "last": {"type": "string", "description": "YYYY-MM-DD, including it"}}}},
    "question": _nullable("One short question in Slovak, only when the request can mean more of the listed vehicles, people or routes, or contradicts "
                          "itself. Leave the field in question empty. Never ask about what is merely missing."),
    "not_covered": {"type": "array", "items": {"type": "string"},
                    "description": "Conditions of the request that the other fields cannot express, each as a short sentence in Slovak."},
}
SCHEMA = {"type": "object", "properties": _PROPERTIES, "required": list(_PROPERTIES), "additionalProperties": False}
INSTRUCTIONS = (
    "Turn the request of the user into the settings of regular business trips. It is most likely in Slovak. Use null or an empty "
    "list for anything the request does not say, never guess or calculate it. Use only ids from the lists below. One request has one "
    "route. Days that already have another trip are always left out, so that condition is covered. Put every other condition that does "
    "not fit into the fields, such as every second week or another route on some days, into not_covered. ")
FURTHER = (
    "The settings already exist and the user wants to change them. Return the current settings completely, including left_out, and change "
    "only what the new request asks for. The earlier requests are only for context, the current settings are newer. ")


# ---------- single trips ----------

_SHARED = ("route", "origin", "destination", "leaves_at", "returns_at", "purpose", "transport", "vehicle", "crew", "km")
_TRIP = {
    "id": _nullable("id of the current trip this one continues, null for a new one."),
    "starts_on": _nullable("Day of departure, YYYY-MM-DD."), "ends_on": _nullable("Day of return, YYYY-MM-DD."),
} | {k: _PROPERTIES[k] for k in _SHARED}
TRIPS_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["trips", "regular", "fuel_price", "question", "not_covered"], "properties": {
    "trips": {"type": "array", "description": "Every trip separately, in the order of their days. The same trip on three dates is three trips.",
              "items": {"type": "object", "properties": _TRIP, "required": list(_TRIP), "additionalProperties": False}},
    "regular": {"type": "boolean", "description": "true only when the request repeats one trip on days of the week in a period, such as every "
                                                  "Tuesday until the end of the year, and names no exact dates. Leave trips empty then."}}
    | {k: _PROPERTIES[k] for k in ("fuel_price", "question", "not_covered")}}
TRIPS_INSTRUCTIONS = (
    "Turn the request of the user into business trips. It is most likely in Slovak. Use null or an empty list for anything the request "
    "does not say, never guess or calculate it. Use only ids from the lists below. What the request says once for all trips belongs to each "
    "of them. A date without a year is the one nearest to today. Put every condition that does not fit into the fields, such as a trip "
    "through more countries, into not_covered. ")
TRIPS_FURTHER = (
    "The trips already exist and the user wants to change them. Return all current trips completely with their ids, leave out only those "
    "the user does not want any more, add new ones, and change only what the new request asks for. The earlier requests are only for "
    "context, the current trips are newer. ")
MAX_TRIPS = 40
_ASSUMED_TRIP = {"first": "deň cesty", "leaves_at": "čas odchodu", "returns_at": "čas návratu"}


@dataclass
class Plan:
    values: dict                 # settings with the period, as the form has them
    source: str                  # of the fuel prices
    notes: list[str] = field(default_factory=list)  # what the user should look at
    question: str = ""           # of AI, the user answers with a further text
    left_out: list[str] = field(default_factory=list)  # first and last day, "2026-10-13/2026-10-13"

    @property
    def form(self) -> FormData:
        return FormData([(k, v) for k, value in self.values.items() for v in (value if isinstance(value, list) else [value])])



@dataclass
class Trips:
    regular: bool            # the same trip on days of the week, for the other page
    source: str
    question: str
    plans: list[Plan] = field(default_factory=list)
    numbers: list[int] = field(default_factory=list)  # which of the current trips it continues, 0 for a new one
    notes: list[str] = field(default_factory=list)


def _spans(left_out: list[str]) -> list[tuple[str, str]]:
    found = [tuple(_valid(date, part) for part in span.split("/")) for span in left_out]
    return [s for s in found if len(s) == 2 and all(s)]


def left_days(found: travel_plans.Overview, left_out: list[str]) -> set[str]:
    """Regular trips that are not marked because of the text."""
    return {d.id for d in found.days for first, last in _spans(left_out) if first <= d.id <= last}


def current_form(text: str) -> FormData | None:
    """The form with the days as the page sends it along with a further text."""
    return FormData(parse_qsl(text, keep_blank_values=True)) if text else None


def _unmarked(form) -> list[str]:
    """Days on the screen that the user or an earlier text has left out. Those without a price are not marked only because of it."""
    shown = [k.removeprefix("purpose_") for k in form if k.startswith("purpose_") and _valid(date, k.removeprefix("purpose_"))]
    marked = set(form.getlist("days"))
    return [d for d in shown if d not in marked and form.get(f"price_{d}", "-").strip() and date.fromisoformat(d).weekday() < 5]


def _current(form) -> dict:
    """The form in the same shape as the answer."""
    values = travel_plans.settings(form)
    left = [(d, d) for d in _unmarked(form)] if form.get("shown") else _spans(form.getlist("left_out"))
    return {k: values[k] or None for k in ("origin", "destination", "leaves_at", "returns_at", "nights", "purpose", "transport", "km")} | {
        "first": form.get("first") or None, "last": form.get("last") or None, "weekdays": [int(d) for d in values["weekdays"]],
        "vehicle": values["vehicle_id"] if values["transport"] == PRIVATE_CAR else None, "crew": values["crew"], "holidays": values["holidays"],
        "left_out": [{"first": first, "last": last} for first, last in left]}


def of_trip(form) -> FormData:
    """The form of a single trip as settings for its day."""
    def moment(key):
        try:
            return datetime.fromisoformat(form.get(key) or "")
        except ValueError:
            return None
    start, end = moment("starts_at"), moment("ends_at")
    values = {k: str(form.get(k) or "") for k in travel_plans._TEXTS}
    if start:
        values |= {"first": start.date().isoformat(), "leaves_at": start.time().isoformat("minutes")}
    if end:
        values |= {"returns_at": end.time().isoformat("minutes"), "nights": str(max(0, (end.date() - (start or end).date()).days))}
    if values["country"]:
        values |= {"border_out": str(form.get("stay_entered") or "")[11:16], "border_back": str(form.get("abroad_to") or "")[11:16],
                   "abroad_rate": str(form.get("stay_rate") or "")}
    return FormData([*values.items(), *(("crew", c) for c in form.getlist("crew"))])


def _last_day(first: str, nights: str) -> str:
    return date.fromordinal(date.fromisoformat(first).toordinal() + int(nights)).isoformat() if first and nights.isdecimal() and len(nights) < 4 else first


def _current_trip(number: int, form) -> dict:
    now, first = _current(form), _valid(date, str(form.get("first") or ""))
    return {"id": str(number), "starts_on": first or None, "ends_on": _last_day(first, now["nights"] or "0") or None} | {k: now[k] for k in _SHARED if k in now}


def _lists() -> tuple[list[dict], list[dict], list[dict]]:
    return ([p for p in travel.people() if not p["archived"]], [v for v in travel.vehicles() if not v["archived"]], travel.routes())


def _context(today: date) -> str:
    """Only what the request can name: no plates, rates or trips."""
    people, vehicles, routes = _lists()
    names = {str(p["id"]): p["name"] for p in people}
    return json.dumps({
        "today": f"{today.isoformat()}, weekday {today.weekday()}",
        "frequent_routes": [{"id": str(r["id"]), "origin": r["origin"], "destination": r["destination"], "purpose": r["purpose"]} for r in routes],
        "private_vehicles": [{"id": str(v["id"]), "name": v["name"], "owner": v["person"]} for v in vehicles],
        "company_cars": [c["name"] for c in logbook.cars() if not c["archived"]],
        "people": [{"id": i, "name": name} for i, name in names.items()]}, ensure_ascii=False)


def _text(raw: dict, key: str) -> str:
    return " ".join(raw[key].split())[:200] if isinstance(raw.get(key), str) else ""


def _items(raw: dict, key: str) -> list[str]:
    return [str(v) for v in raw[key]] if isinstance(raw.get(key), list) else []


def _valid(kind, value: str) -> str:
    try:
        found = kind.fromisoformat(value)
    except ValueError:
        return ""
    return found.isoformat("minutes") if kind is time else found.isoformat()


def _known(origin: str, destination: str, route: dict | None, routes: list[dict]) -> tuple[dict | None, dict | None]:
    """The last used settings and the frequent route between the towns."""
    def same(values):
        return _plain(values["destination"]) == _plain(destination) and (not origin or _plain(values["origin"]) == _plain(origin))
    saved = next((p["settings"] for p in travel_plans.plans() if same(p["settings"])), None) if destination else None
    return saved, route or (next((r for r in routes if same(r)), None) if destination else None)


def read(connection: ai.Connection, text: str, defaults: dict, today: date | None = None, current: FormData | None = None,
         earlier: list[str] = (), question: str = "") -> Plan:
    """defaults: the form as it opens, with the period. current: the form a further text changes, with the earlier texts
    and the question the text may answer. Raises ValueError when the text cannot be read."""
    instructions = INSTRUCTIONS + (FURTHER if current else "")
    return _plan(_ask(connection, text, instructions, SCHEMA, today, _current(current) if current else None, earlier, question), defaults, current)


def read_trips(connection: ai.Connection, text: str, defaults: dict, today: date | None = None, current: list[FormData] = (),
               earlier: list[str] = (), question: str = "") -> Trips:
    """Single trips, each as settings for its day. current: those a further text changes."""
    instructions = TRIPS_INSTRUCTIONS + (TRIPS_FURTHER if current else "")
    now = [_current_trip(n, form) for n, form in enumerate(current, 1)]
    raw = _ask(connection, text, instructions, TRIPS_SCHEMA, today, now, earlier, question)
    found = Trips(raw.get("regular") is True, _PRICES.get(raw.get("fuel_price"), travel_plans.AUTO), _text(raw, "question"))
    items = [t for t in raw["trips"] if isinstance(t, dict)] if isinstance(raw.get("trips"), list) else []
    if len(items) > MAX_TRIPS:
        raise ValueError(f"Naraz sa dá zadať najviac {MAX_TRIPS} ciest. Rozdeľ ich.")
    for item in items:
        number = int(item["id"]) if str(item.get("id")).isdecimal() and 1 <= int(item["id"]) <= len(current) else 0
        if number in found.numbers:
            number = 0  # a copy is a new trip
        first, last = (_valid(date, _text(item, k)) for k in ("starts_on", "ends_on"))
        nights = (date.fromisoformat(last) - date.fromisoformat(first)).days if first and last else 0
        days = {"first": first, "last": first, "nights": str(nights) if last and nights >= 0 else None}
        plan = _plan(item | days, defaults, current[number - 1] if number else None, _ASSUMED_TRIP)
        found.plans.append(plan)
        found.numbers.append(number)
        found.notes += [n for n in plan.notes if n not in found.notes]
    found.notes += _not_covered(raw)
    return found


def _ask(connection: ai.Connection, text: str, instructions: str, schema: dict, today: date | None, current, earlier: list[str], question: str) -> dict:
    text = text.strip()
    if not text:
        raise ValueError("Napíš, aké cesty chceš zadať.")
    if len(text) > MAX_LENGTH:
        raise ValueError(f"Zadanie môže mať najviac {MAX_LENGTH} znakov.")
    parts = [instructions, f"Lists: {_context(today or date.today())}"]
    parts += [f"Earlier request: {e[:MAX_LENGTH]}" for e in earlier[-MAX_EARLIER:]]
    if current:
        parts.append(f"Current settings: {json.dumps(current, ensure_ascii=False)}")
    if question:
        parts.append(f"Your question, which the request may answer: {question[:300]}")
    return connection.ask("\n".join([*parts, f"Request: {text}"]), "", b"", schema)


def _not_covered(raw: dict) -> list[str]:
    return [f"Toto sa nastaviť nedalo, uprav ručne: {n[:200]}" for n in _items(raw, "not_covered")[:10] if n.strip()]


def _plan(raw: dict, defaults: dict, current: FormData | None = None, assumed: dict = _ASSUMED) -> Plan:
    """Only values of the expected form, whatever the model returned."""
    people, vehicles, routes = _lists()
    route = next((r for r in routes if str(r["id"]) == raw.get("route")), None)
    origin, destination = _text(raw, "origin"), _text(raw, "destination")
    if route and destination and _plain(destination) != _plain(route["destination"]) or route and origin and _plain(origin) != _plain(route["origin"]):
        route = None  # the towns in the request matter more
    if route:
        origin, destination = route["origin"], route["destination"]
    if current:
        defaults = travel_plans.settings(current) | {k: _valid(date, current.get(k) or "") or defaults[k] for k in ("first", "last")}
        origin, destination = origin or defaults["origin"], destination or defaults["destination"]
    moved = not current or (_plain(origin), _plain(destination)) != (_plain(defaults["origin"]), _plain(defaults["destination"]))
    saved, route = _known(origin, destination, route, routes) if moved else (None, None)

    values = {k: "" for k in (*travel_plans._TEXTS, *travel_plans.ROUTES)} | {"nights": "0", "crew": [], "holidays": []} | defaults
    if current and moved:  # they belong to the previous towns
        values |= {k: "" for k in ("country", "km", "special_km", "abroad_rate", "border_out", "border_back")}
    if route:
        route = route | {"vehicle_id": None if route["vehicle_archived"] else route["vehicle_id"]}
        values = travel_plans._of_route(values, route)
    if saved:  # other routes of its days do not belong to the request
        values |= {k: v for k, v in saved.items() if v and k not in (*travel_plans.ROUTES, "weekdays", "holidays")}
    if current:  # only the towns have changed, not who travels and how
        values |= {k: defaults[k] for k in ("transport", "vehicle_id", "trailer", "crew", "nights", "note")}
    values |= {k: v for k, v in (("origin", origin), ("destination", destination)) if v and moved and not (saved or route)}
    if not values["country"] and len(abroad := places.countries(values["destination"])) == 1:
        values["country"] = abroad[0]

    given = {"first": _valid(date, _text(raw, "first")), "last": _valid(date, _text(raw, "last")),
             "leaves_at": _valid(time, _text(raw, "leaves_at")), "returns_at": _valid(time, _text(raw, "returns_at")),
             "nights": _text(raw, "nights"), "purpose": _text(raw, "purpose"), "km": _number(raw.get("km"), 20000)}
    if current:  # what was only repeated is not a wish, the new route can have its own
        given = {k: v if v != (_number(defaults[k], 20000) if k == "km" else defaults[k]) else "" for k, v in given.items()}
    values |= {k: v for k, v in given.items() if v}
    if given["km"]:
        values["special_km"] = ""  # a part of the other distance
    from_known = {k for k in travel.ROUTE_TIMES if saved and saved.get(k) or route and route[k]}
    notes = [f"V zadaní nebolo, skontroluj: {', '.join(missing)}."] if (
        missing := [label for k, label in assumed.items() if not current and not given[k] and k not in from_known]) else []
    values["weekdays"] = sorted({d for d in _items(raw, "weekdays") if d in tuple("0123456")}) or list(defaults.get("weekdays", []))
    values["holidays"] = [c for c in holidays.COUNTRIES if c in _items(raw, "holidays")]

    vehicle = next((v for v in vehicles if str(v["id"]) == raw.get("vehicle")), None)
    transport = raw.get("transport") if raw.get("transport") in travel.TRANSPORT else ""
    if transport or vehicle:
        values["transport"] = transport or PRIVATE_CAR
    before = values["vehicle_id"]
    if values["transport"] == PRIVATE_CAR:
        vehicle = vehicle or next((v for v in vehicles if str(v["id"]) == before), None) or (vehicles[0] if len(vehicles) == 1 else None)
        values["vehicle_id"] = str(vehicle["id"]) if vehicle else ""
        if values["vehicle_id"] != before:
            values["special_km"] = values["trailer"] = ""  # of the other vehicle
    else:
        values["vehicle_id"] = values["trailer"] = ""
    active = {str(p["id"]) for p in people}
    crew = {c for c in _items(raw, "crew") if c in active} or {c for c in values["crew"] if c in active}
    if values["transport"] == PRIVATE_CAR and vehicle:
        crew.add(str(vehicle["person_id"]))  # gets the compensation
    values["crew"] = sorted(crew)
    if values["country"]:
        known = travel.COUNTRIES.get(values["country"])
        values["abroad_rate"] = values["abroad_rate"] or (fmt_num(known.amount) if known else "")
        values["pocket_percent"] = values["pocket_percent"] or travel_plans.db.get_settings()["travel_pocket_percent"]
    notes += _not_covered(raw)
    spans = [s for s in raw["left_out"] if isinstance(s, dict)] if isinstance(raw.get("left_out"), list) else []
    left_out = [f"{first}/{last}" for first, last in _spans([f"{_text(s, 'first')}/{_text(s, 'last')}" for s in spans])]
    return Plan(values, _PRICES.get(raw.get("fuel_price"), travel_plans.AUTO), notes, _text(raw, "question"), left_out)
