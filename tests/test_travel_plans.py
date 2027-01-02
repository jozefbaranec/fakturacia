from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from lxml import html
from starlette.datastructures import FormData

from app import db, exchange_rates, fuel_prices, holidays, logbook, profiles, receipts, travel, travel_plans
from app.main import app
from tests.web_client import FormClient

URL = "/p/firma/cesty/pravidelne"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: pytest.fail("no prices needed"))
    token = db.use(profiles.create("Firma", "firma").path)
    yield FormClient(app, base_url="http://127.0.0.1")
    db.release(token)


@pytest.fixture
def jana(client):
    return travel.save_person(None, {"name": "Jana Vymyslená", "role": "employee"})


@pytest.fixture
def vehicle(jana):
    return travel.save_vehicle(None, {"name": "Fabia", "plate": "BA222YY", "person_id": str(jana), "kind": "car", "fuel": "petrol",
                                      "norm": "single", "consumption": "6", "agreed_on": "2026-01-01"})


def form(person, weekdays="13", free=("sk",), days=(), **values):
    """Every Tuesday and Thursday from Stupava to Nitra."""
    values = {"first": "2026-12-01", "last": "2026-12-31", "leaves_at": "07:00", "returns_at": "15:00", "nights": "0", "origin": "Stupava",
              "destination": "Nitra", "purpose": "Servis", "transport": "other"} | values
    return FormData([*values.items(), ("crew", str(person)), *(("weekdays", d) for d in weekdays), *(("holidays", c) for c in free),
                     *(("days", d) for d in days)])


def offered(rows):
    return [r.id[5:] for r in rows if not r.skipped]


# ---------- holidays ----------

def free_days(country, year):
    days = (date(year, 1, 1) + timedelta(days=n) for n in range(365))
    return [d.isoformat()[5:] for d in days if holidays.name(country, d)]


def test_slovak_holidays():
    assert free_days("sk", 2027) == ["01-01", "01-06", "03-26", "03-29", "05-01", "05-08", "07-05", "08-29", "09-15", "11-01", "12-24", "12-25",
                                     "12-26"]
    # an exception only for this year
    assert free_days("sk", 2026) == ["01-01", "01-06", "04-03", "04-06", "05-01", "07-05", "08-29", "11-01", "12-24", "12-25", "12-26"]


def test_austrian_holidays():
    assert free_days("at", 2026) == ["01-01", "01-06", "04-06", "05-01", "05-14", "05-25", "06-04", "08-15", "10-26", "11-01", "12-08", "12-25",
                                     "12-26"]
    assert [d for d in free_days("at", 2027) if d[:2] in ("03", "05")] == ["03-29", "05-01", "05-06", "05-17", "05-27"]


# ---------- days ----------

def test_days_of_the_week_without_holidays(jana):
    rows = travel_plans.propose(form(jana))
    assert offered(rows) == ["12-01", "12-03", "12-08", "12-10", "12-15", "12-17", "12-22", "12-29", "12-31"]
    assert [(r.id, r.skipped) for r in rows if r.skipped] == [("2026-12-24", "Štedrý deň (Slovensko)")]
    assert "12-24" in offered(travel_plans.propose(form(jana, free=())))


def test_holidays_of_both_countries(jana):
    rows = travel_plans.propose(form(jana, weekdays="024", free=("sk", "at"), first="2026-05-01", last="2026-05-31"))
    assert [r.id[5:] for r in rows if r.skipped] == ["05-01", "05-25"] and "05-08" in offered(rows)


def test_days_already_taken_or_closed(jana):
    travel.save(None, form(jana, starts_at="2026-12-08T12:00", ends_at="2026-12-08T20:00", destination="Martin"))
    travel.close("2026-11")
    rows = {r.id[5:]: r.skipped for r in travel_plans.propose(form(jana, first="2026-11-26"))}
    assert "Martin" in rows["12-08"] and "uzavretý" in rows["11-26"] and rows["12-10"] == ""


def test_another_trip_at_a_different_time_of_the_day(client, jana):
    travel.save(None, form(jana, starts_at="2026-12-08T17:00", ends_at="2026-12-08T20:00", destination="Martin"))
    day = next(r for r in travel_plans.propose(form(jana)) if r.id == "2026-12-08")
    assert not day.skipped and "Martin" in day.other and not day.sure
    page = client.post(URL, data=dict_of(form(jana)) | {"akcia": "dni"}).text
    assert 'value="2026-12-08" >' in page and 'value="2026-12-10" checked' in page
    assert travel_plans.create(form(jana, days=("2026-12-08",))) == 1  # both are possible


def test_overlap_within_the_list(jana):
    assert offered(travel_plans.propose(form(jana, weekdays="01", nights="1", last="2026-12-09"))) == ["12-01", "12-07"]


@pytest.mark.parametrize("values, error", [
    ({"last": "2026-11-01"}, "po jeho začiatku"), ({"last": "2028-01-01"}, "najviac rok"), ({"weekdays": ""}, "Dni v týždni"),
    ({"purpose": ""}, "Účel"), ({"leaves_at": ""}, "Odchod"), ({"returns_at": "06:00"}, "Koniec cesty"), ({"nights": "-1"}, "nocí"),
    ({"transport": ""}, "Doprava"), ({"transport": "private_car"}, "Vozidlo"), ({"country": "Rakúsko", "border_back": "14:00"}, "Odchod zo SR"),
    ({"country": "Rakúsko", "border_out": "06:00", "border_back": "14:00"}, "pred začiatkom cesty"),
])
def test_wrong_settings(jana, values, error):
    with pytest.raises(ValueError, match=error):
        travel_plans.propose(form(jana, **values))


# ---------- creating ----------

def test_nothing_is_saved_when_one_day_is_wrong(jana, vehicle, monkeypatch):
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [])
    values = {"transport": "private_car", "vehicle_id": str(vehicle), "km": "190", "price_2026-12-01": "1,5", "last": "2026-12-04"}
    with pytest.raises(ValueError, match="03.12.2026: Cena paliva"):
        travel_plans.create(form(jana, days=("2026-12-01", "2026-12-03"), **values))
    assert travel.in_month("2026-12") == [] and travel_plans.plans() == []
    assert travel_plans.create(form(jana, days=("2026-12-01",), **values)) == 1
    [trip] = travel.in_month("2026-12")
    assert (trip.km, trip.fuel_prices, trip.fuel_source, trip.drive.total > 0) == (190, "1.5", "statistics", True)


def test_prices_by_the_day(jana, vehicle, monkeypatch):
    week = fuel_prices.Week(date(2026, 11, 30), date(2026, 12, 6), {"CP_07202102": "1.555"})
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [week] if year == 2026 else [])
    first, *_, last = travel_plans.propose(form(jana, transport="private_car", vehicle_id=str(vehicle), km="190"))
    assert first.price == "1,555" and last.price == "" and "ešte nezverejnil" in last.note


def test_days_without_a_price_are_not_marked(client, jana, vehicle, monkeypatch):
    week = fuel_prices.Week(date(2026, 11, 30), date(2026, 12, 6), {"CP_07202102": "1.555"})
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [week] if year == 2026 else [])
    page = client.post(URL, data=dict_of(form(jana, transport="private_car", vehicle_id=str(vehicle), km="190")) | {"akcia": "dni"}).text
    assert 'value="2026-12-03" checked' in page and 'value="2026-12-10" >' in page


def test_unavailable_service_is_asked_once(jana, vehicle, monkeypatch):
    asked = []

    def weeks(year):
        asked.append(year)
        raise fuel_prices.PriceError("Nedostupné")
    monkeypatch.setattr(fuel_prices, "weeks", weeks)
    rows = travel_plans.propose(form(jana, transport="private_car", vehicle_id=str(vehicle), km="190"))
    assert len(asked) == 1 and {r.note for r in rows if not r.skipped} == {"Nedostupné"}


def test_abroad(jana):
    travel_plans.create(form(jana, weekdays="0", free=("sk", "at"), days=("2026-12-07",), destination="Viedeň", country="Rakúsko",
                             border_out="08:15", border_back="13:45"))
    [trip] = travel.in_month("2026-12")
    [stay] = trip.stays
    assert (stay["entered"], trip.abroad_to, trip.country, stay["eur"]) == ("2026-12-07T08:15", "2026-12-07T13:45", "Rakúsko", 45)


def test_abroad_in_another_currency(jana, monkeypatch):
    monkeypatch.setattr(exchange_rates, "for_trip", lambda currency, day: {("CZK", 12): D("24.357")}[currency, day.month])
    travel_plans.create(form(jana, weekdays="0", days=("2026-12-07",), destination="Brno", country="Česko", border_out="08:00", border_back="14:01"))
    [trip] = travel.in_month("2026-12")
    assert trip.stays[0] | {"entered": ""} == {"country": "Česko", "entered": "", "rate": "600", "currency": "CZK", "exchange": "24.357", "eur": D("24.6336")}
    assert trip.total == D("12.32")


def test_page(client, jana):
    assert "Stupava" not in client.get(URL).text
    page = client.post(URL, data=dict_of(form(jana)) | {"akcia": "dni"}).text
    assert "Štedrý deň (Slovensko)" in page and 'value="2026-12-01" checked' in page and 'value="2026-12-24" disabled' in page
    chosen = dict_of(form(jana, days=("2026-12-01", "2026-12-03"))) | {"akcia": "vytvorit", "shown": travel_plans.fingerprint(form(jana))}
    changed = client.post(URL, data=chosen | {"destination": "Trnava"}).text
    assert "Nastavenie sa zmenilo" in changed and travel.in_month("2026-12") == []
    assert "Vytvorené cesty: 2" in client.post(URL, data=chosen).text
    assert [t.destination for t in travel.in_month("2026-12")] == ["Nitra", "Nitra"]
    again = client.post(URL, data=chosen).text  # sent twice
    assert "V tom čase už je cesta Nitra" in again and len(travel.in_month("2026-12")) == 2


def dict_of(values):
    return {k: values.getlist(k) if len(values.getlist(k)) > 1 else values[k] for k in values}


def test_settings_for_the_next_time(client, jana):
    travel_plans.create(form(jana, days=("2026-12-01",)))
    travel_plans.create(form(jana, days=("2026-12-03",), leaves_at="06:30"))
    [plan] = travel_plans.plans()
    assert plan["days"] == "utorok, štvrtok" and plan["settings"]["leaves_at"] == "06:30"
    page = client.get(f"{URL}?pouzit={plan['id']}").text
    assert 'value="06:30"' in page and 'name="weekdays" value="1" checked' in page and 'name="weekdays" value="0" checked' not in page
    client.post(f"{URL}/{plan['id']}/zmazat")
    assert travel_plans.plans() == [] and len(travel.in_month("2026-12")) == 2


def test_company_car_waits_for_the_odometer(jana):
    logbook.save_car(None, {"name": "Superb", "plate": "BA111XX", "started_on": "2026-12-01", "started_km": "1"})
    travel_plans.create(form(jana, transport="company_car", days=("2026-12-01",)))
    assert "knihe jázd" in travel.in_month("2026-12")[0].warnings[0]


# ---------- waiting receipts ----------

def upload(payer, *documents):
    from tests.test_receipts import FakeAI, found
    for values in documents:
        n = receipts.count()
        [receipt_id], _ = receipts.upload([(f"{n}.pdf", b"%PDF-" + repr(values).encode())], str(payer))
        receipts.read(FakeAI(found(**({"city": "Nitra", "total": f"{n + 1}.10"} | values))), receipt_id)


FUEL = {"kind": "fuel", "merchant": "Pumpa", "fuel": "petrol", "fuel_quantity": "40", "fuel_unit_price": "1.40", "city": "Stupava"}


@pytest.fixture
def drive(vehicle, monkeypatch):
    week = fuel_prices.Week(date(2026, 11, 30), date(2026, 12, 31), {"CP_07202102": "1.555"})
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [week])
    return {"transport": "private_car", "vehicle_id": str(vehicle), "km": "210", "weekdays": "1"}


def filled(found, days=(), extras=(), **values):
    """What the page sends when the days and the trips from receipts are marked."""
    values |= {f"seen_{d.id}": d.version for d in found.days} | {f"price_{d.id}": d.price for d in found.days}
    for e in found.extras:
        values = {f"seen_{e.id}": e.version, f"purpose_{e.id}": "Servis", f"km_{e.id}": "100", f"price_{e.id}": e.price, f"leaves_{e.id}": "09:00",
                  f"returns_{e.id}": "15:00"} | values
    return [*values.items(), *(("days", f"2026-12-{d}") for d in days), *(("extras", e.id) for e in extras)]


def joined(base, more):
    return FormData([*base.multi_items(), *more])


def test_receipts_are_added_to_the_regular_trips(jana, drive):
    upload(jana, {"issued_on": "2026-12-01"}, FUEL | {"issued_on": "2026-12-08"})
    base = form(jana, **drive)
    found = travel_plans.overview(base)
    assert [(d.id[8:], len(d.receipts), d.price) for d in found.days[:3]] == [("01", 1, "1,555"), ("08", 1, "1,40"), ("15", 0, "1,555")]
    assert found.extras == [] and found.left == 0
    assert travel_plans.create(joined(base, filled(found, ("01", "08")))) == 2
    one, two = travel.in_month("2026-12")
    assert [d["kind"] for d in one.documents] == ["parking"] and one.fuel_source == "statistics" and one.warnings == []
    assert (two.fuel_source, two.fuel_prices, len(two.refuels)) == ("receipt", "1.40", 1) and receipts.count() == 0


def test_receipt_from_another_town_on_a_regular_day(client, jana, drive):
    upload(jana, {"city": "Košice", "issued_on": "2026-12-08"})
    base = form(jana, **drive)
    found = travel_plans.overview(base)
    day, [extra] = found.days[1], found.extras
    assert "Košice" in day.conflict and day.receipts == [] and extra.values["destination"] == "Košice"
    page = client.post(URL, data=dict_of(base) | {"akcia": "dni"}).text
    assert 'value="2026-12-01" checked' in page and 'value="2026-12-08" >' in page and "Ďalšie cesty podľa bločkov" in page
    with pytest.raises(ValueError, match="prekrývajú"):
        travel_plans.create(joined(base, filled(found, ("08",), [extra])))
    assert travel.in_month("2026-12") == [] and receipts.count() == 1
    assert travel_plans.create(joined(base, filled(found, ("01",), [extra]))) == 2
    trip = travel.in_month("2026-12")[1]
    assert (trip.destination, trip.km, trip.starts_at, trip.fuel_prices, len(trip.documents)) == ("Košice", 100, "2026-12-08T09:00", "1.555", 1)


def test_fuel_from_another_town_on_a_regular_day(client, jana, drive):
    travel.save_route(None, {"origin": "Stupava", "destination": "Košice", "priority": "2", "purpose": "Servis",
                             "vehicle_id": drive["vehicle_id"], "km": "800"})
    upload(jana, FUEL | {"city": "Košice", "issued_on": "2026-12-08"}, FUEL | {"city": "Nitra", "issued_on": "2026-12-15", "fuel_quantity": "41"})
    base = form(jana, **drive)
    found = travel_plans.overview(base)
    [extra] = found.extras
    assert [d.fuel_town for d in found.days[:3]] == ["", "Košice", ""]
    assert extra.values["destination"] == "Košice" and not extra.complete  # neither of them is marked
    page = client.post(URL, data=dict_of(base) | {"akcia": "dni"}).text
    assert 'value="2026-12-08" >' in page and 'value="2026-12-15" checked' in page and "Tankovanie v inom meste: Košice" in page
    with pytest.raises(ValueError, match="prekrývajú"):
        travel_plans.create(joined(base, filled(found, ("08",), [extra])))
    with db.atomic():  # fuel bought on the way
        assert travel_plans.create(joined(base, filled(found, ("08",)))) == 1
        assert [(t.destination, t.fuel_prices) for t in travel.in_month("2026-12")] == [("Nitra", "1.40")] and receipts.count() == 1
        travel.delete(travel.in_month("2026-12")[0])
    upload(jana, FUEL | {"city": "Košice", "issued_on": "2026-12-22", "fuel_quantity": "42"})
    found = travel_plans.overview(base)
    assert travel_plans.create(joined(base, filled(found, ("15",), found.extras))) == 2
    assert [(t.destination, len(t.refuels)) for t in travel.in_month("2026-12")] == [("Nitra", 1), ("Košice", 1)] and receipts.count() == 0


def test_fuel_on_the_way_when_another_receipt_is_from_the_destination(jana, drive):
    upload(jana, FUEL | {"city": "Trnava", "issued_on": "2026-12-08"}, {"issued_on": "2026-12-08"})
    found = travel_plans.overview(form(jana, **drive))
    assert (found.days[1].fuel_town, len(found.days[1].receipts), found.extras) == ("", 2, [])


def test_receipts_from_free_days_are_not_marked(jana, drive):
    travel.save_route(None, {"origin": "Stupava", "destination": "Nitra", "priority": "2", "purpose": "Servis",
                             "vehicle_id": drive["vehicle_id"], "km": "210"})
    upload(jana, {"issued_on": "2026-12-09"}, {"issued_on": "2026-12-12"}, {"issued_on": "2026-12-24"})
    extras = travel_plans.overview(form(jana, **drive)).extras
    assert [(e.day.day, e.rest, e.complete) for e in extras] == [(9, "", True), (12, "sobota", False), (24, "Štedrý deň (Slovensko)", False)]
    assert [s.rest for s in receipts.suggestions(receipts.waiting(), "Stupava")] == [e.rest for e in extras]


def test_trip_from_a_refuelling(jana, drive):
    upload(jana, FUEL | {"city": "Trnava", "issued_on": "2026-12-09"})
    base = form(jana, **drive)
    found = travel_plans.overview(base)
    assert not found.extras[0].needs_price
    assert travel_plans.create(joined(base, filled(found, (), found.extras))) == 1
    [trip] = travel.in_month("2026-12")
    assert (trip.destination, trip.fuel_source, trip.fuel_prices, len(trip.refuels)) == ("Trnava", "receipt", "1.40", 1)


def test_what_the_user_has_to_check(jana, drive):
    peter = travel.save_person(None, {"name": "Peter Vymyslený", "role": "employee"})
    upload(jana, {"issued_on": "2026-12-01", "unsure": ["total"]}, FUEL | {"issued_on": "2026-12-07"},
           {"issued_on": "2026-12-09", "currency": "CZK"}, {"kind": "transport_ticket", "travel_to": "Martin", "issued_on": "2026-12-10"})
    upload(peter, {"issued_on": "2026-12-08"})
    base = form(jana, **drive)
    found = travel_plans.overview(base)
    assert (len(found.days[0].receipts), len(found.days[0].to_check), found.days[1].receipts) == (0, 1, [])
    assert ["eurá" in e.problem or "Doprava" in e.problem for e in found.extras] == [True, True]
    assert found.left == 2  # the refuelling at home and what Peter paid
    with pytest.raises(ValueError, match="eurá"):
        travel_plans.create(joined(base, filled(found, (), found.extras[:1])))


def test_receipts_changed_since_they_were_shown(jana, drive):
    base = form(jana, **drive)
    shown = filled(travel_plans.overview(base), ("01",))
    upload(jana, {"issued_on": "2026-12-01"})
    with pytest.raises(ValueError, match="medzitým zmenili"):
        travel_plans.create(joined(base, shown))
    assert travel.in_month("2026-12") == []


def test_nothing_is_saved_when_a_receipt_fails(jana, drive, monkeypatch):
    upload(jana, {"issued_on": "2026-12-01"}, {"issued_on": "2026-12-08"}, {"issued_on": "2026-12-09"})
    base = form(jana, **drive)
    found = travel_plans.overview(base)
    data = joined(base, filled(found, ("01", "08"), found.extras))
    for name in ("assign", "create_trip"):
        real, calls = getattr(receipts, name), []

        def fail_last(*args):
            calls.append(args)
            real(*args)
            if name == "create_trip" or len(calls) == 2:
                raise ValueError("Tento bloček je už priradený alebo zmazaný.")
        with monkeypatch.context() as m:
            m.setattr(receipts, name, fail_last)
            with pytest.raises(ValueError, match="už priradený"):
                travel_plans.create(data)
        assert travel.in_month("2026-12") == [] and receipts.count() == 3 and travel_plans.plans() == []
    assert travel_plans.create(data) == 3 and receipts.count() == 0


def test_filled_values_stay_after_an_error(client, jana, drive):
    upload(jana, {"issued_on": "2026-12-09"})
    base = form(jana, **drive)
    found = travel_plans.overview(base)
    key = found.extras[0].id
    data = joined(base, filled(found, ("01",), found.extras, **{f"purpose_{key}": "Školenie", f"km_{key}": "x"}))
    page = client.post(URL, data=dict_of(data) | {"akcia": "vytvorit", "shown": travel_plans.fingerprint(base)}).text
    assert "09.12.2026, Nitra: Kilometre" in page and 'value="Školenie"' in page and f'name="extras" value="{key}" checked' in page
    assert travel.in_month("2026-12") == []


def test_stored_trip_to_another_town(jana):
    travel.save(None, form(jana, starts_at="2026-12-01T07:00", ends_at="2026-12-01T15:00"))
    upload(jana, {"city": "Košice", "issued_on": "2026-12-01"}, {"city": "Stupava", "issued_on": "2026-12-01"})
    assert [bool(r.notes) for r in receipts.waiting()] == [True, False]


@pytest.mark.parametrize("day", ["01", "09"])
def test_reread_receipt_requires_new_confirmation(jana, drive, day):
    from tests.test_receipts import FakeAI, found

    details = {"city": "Nitra", "issued_on": f"2026-12-{day}"}
    upload(jana, details)
    base = form(jana, **drive)
    shown = travel_plans.overview(base)
    selected = ("01",) if day == "01" else ()
    submitted = joined(base, filled(shown, selected, shown.extras))
    [receipt] = receipts.waiting()
    receipts.read(FakeAI(found(**details, total="19.90")), receipt.row["id"])
    with pytest.raises(ValueError, match="medzitým zmenili"):
        travel_plans.create(submitted)
    assert not travel.in_month("2026-12") and receipts.count() == 1
    updated = travel_plans.overview(base)
    assert travel_plans.create(joined(base, filled(updated, selected, updated.extras))) == 1
    [trip] = travel.in_month("2026-12")
    assert trip.documents[0]["amount"] == "19.90"


def test_receipt_changed_after_validation_rolls_back_batch(jana, monkeypatch):
    from tests.test_receipts import FakeAI, found

    upload(jana, {"issued_on": "2026-12-01"})
    base = form(jana)
    overview = travel_plans.overview
    submitted = joined(base, filled(overview(base), ("01", "03")))

    def reread_after_preview(data, source):
        shown = overview(data, source)
        receipt = shown.days[0].receipts[0]
        receipts.read(FakeAI(found(city="Nitra", issued_on="2026-12-01", total="19.90")), receipt.row["id"])
        return shown

    monkeypatch.setattr(travel_plans, "overview", reread_after_preview)
    with pytest.raises(ValueError, match="medzitým zmenili"):
        travel_plans.create(submitted)
    assert not travel.in_month("2026-12") and receipts.count() == 1


# ---------- price from the last refuelling ----------

OFFLINE = "Ceny zo Štatistického úradu sa nepodarilo načítať."


@pytest.fixture
def offline(drive, monkeypatch):
    """The office does not answer. Returns the years it was asked for."""
    asked = []

    def weeks(year):
        asked.append(year)
        raise fuel_prices.PriceError(OFFLINE)
    monkeypatch.setattr(fuel_prices, "weeks", weeks)
    return asked


def refuel(vehicle, day, price):
    travel.add_refuel(FormData({"vehicle_id": str(vehicle), "refuel_on": day, "refuel_price": price, "refuel_quantity": "40"}))


def prices(rows):
    return [(r.id[8:], r.price, r.refuel.day.isoformat()[5:] if r.refuel else "") for r in rows]


def sent(found, days, **values):
    return filled(found, days, **({f"refuel_{d.id}": d.refuel.key if d.refuel else "" for d in found.days} | values))


def test_last_refuelling_when_the_office_does_not_answer(jana, drive, vehicle, offline):
    other = travel.save_vehicle(None, {"name": "Golf", "plate": "BA333ZZ", "person_id": str(jana), "kind": "car", "fuel": "diesel",
                                       "norm": "single", "consumption": "5", "agreed_on": "2026-01-01"})
    refuel(vehicle, "2026-12-03", "1.50")
    refuel(other, "2026-12-04", "1.90")
    refuel(vehicle, "2026-12-20", "1.60")
    upload(jana, FUEL | {"issued_on": "2026-12-10"})
    first, *rest = travel_plans.overview(form(jana, **drive)).days
    assert (first.price, first.note) == ("", OFFLINE)  # a later refuelling is not used
    assert prices(rest) == [("08", "1,50", "12-03"), ("15", "1,40", "12-10"), ("22", "1,60", "12-20"), ("29", "1,60", "12-20")]
    assert len(offline) == 1


def test_last_refuelling_when_the_office_has_no_price_yet(jana, drive, vehicle, monkeypatch):
    week = fuel_prices.Week(date(2026, 11, 30), date(2026, 12, 6), {"CP_07202102": "1.555"})
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [week])
    refuel(vehicle, "2026-12-03", "1.50")
    days = travel_plans.propose(form(jana, **drive))
    assert prices(days)[:2] == [("01", "1,555", ""), ("08", "1,50", "12-03")] and "nemá" in days[1].note
    assert prices(travel_plans.propose(form(jana, **drive), travel_plans.OFFICE))[1] == ("08", "", "")


def test_old_refuelling_is_marked(jana, drive, vehicle, offline):
    refuel(vehicle, "2026-10-01", "1.50")
    day = travel_plans.overview(form(jana, **drive)).days[0]
    assert "viac ako mesiac" in day.refuel.label(day.day)


def test_office_has_precedence(jana, drive, vehicle):
    refuel(vehicle, "2026-11-30", "1.50")
    assert prices(travel_plans.overview(form(jana, **drive)).days)[0] == ("01", "1,555", "")
    assert prices(travel_plans.overview(form(jana, **drive), travel_plans.REFUELS).days)[0] == ("01", "1,50", "11-30")


def test_refuelling_is_linked_to_the_trips(jana, drive, vehicle, offline):
    upload(jana, FUEL | {"issued_on": "2026-12-01"})
    refuel(vehicle, "2026-12-16", "1.60")
    base = form(jana, **drive)
    found = travel_plans.overview(base)
    offline.clear()
    # the day of the receipt itself, two more with its price, one with the stored refuelling and one with the user's own price
    data = FormData(dict(sent(found, ())) | {"price_2026-12-29": "1,7"})
    data = joined(base, [*data.items(), *(("days", f"2026-12-{d}") for d in ("01", "08", "15", "22", "29"))])
    assert travel_plans.create(data) == 5 and offline == [] and receipts.count() == 0
    assert [(t.fuel_source, t.fuel_prices, [r["fueled_on"][8:] for r in t.refuels]) for t in travel.in_month("2026-12")] == [
        ("receipt", "1.40", ["01"]), ("receipt", "1.40", ["01"]), ("receipt", "1.40", ["01"]), ("receipt", "1.60", ["16"]), ("statistics", "1.7", [])]
    assert len(travel.refuels()) == 2


def test_refuelling_used_by_a_trip_from_receipts(jana, drive, offline):
    upload(jana, FUEL | {"city": "Trnava", "issued_on": "2026-12-09"}, {"city": "Košice", "issued_on": "2026-12-11"})
    base = form(jana, **drive)
    found = travel_plans.overview(base)
    trnava, kosice = found.extras
    assert (kosice.price, kosice.refuel.day.day) == ("1,40", 9)
    data = joined(base, sent(found, ("15",), **{f"refuel_{kosice.id}": kosice.refuel.key}) + [("extras", trnava.id), ("extras", kosice.id)])
    assert travel_plans.create(data) == 3 and receipts.count() == 0
    assert [(t.destination, t.fuel_prices, len(t.refuels)) for t in travel.in_month("2026-12")] == [
        ("Trnava", "1.40", 1), ("Košice", "1.40", 1), ("Nitra", "1.40", 1)]
    assert len(travel.refuels()) == 1


def test_used_price_keeps_the_suggested_trip(jana, drive, offline):
    upload(jana, FUEL | {"city": "Košice", "issued_on": "2026-12-07"})
    base = form(jana, **drive)
    assert travel_plans.create(joined(base, sent(travel_plans.overview(base), ("08",)))) == 1
    [waiting] = receipts.waiting()
    assert waiting.notes == [] and not waiting.repeated and len(travel.refuels()) == 1
    found = travel_plans.overview(base)
    assert [e.values["destination"] for e in found.extras] == ["Košice"]
    assert prices(found.days[2:3]) == [("15", "1,40", "12-07")]  # once, not also as a waiting receipt
    assert travel_plans.create(joined(base, sent(found, ("15",)) + [("extras", found.extras[0].id)])) == 2
    assert [(t.destination, t.fuel_prices, [r["fueled_on"][8:] for r in t.refuels]) for t in travel.in_month("2026-12")] == [
        ("Košice", "1.40", ["07"]), ("Nitra", "1.40", ["07"]), ("Nitra", "1.40", ["07"])]
    assert len(travel.refuels()) == 1 and receipts.count() == 0


def test_used_refuelling_is_assigned_or_refused(jana, drive, offline):
    upload(jana, FUEL | {"city": "Košice", "issued_on": "2026-12-07"})
    base = form(jana, **drive)
    travel_plans.create(joined(base, sent(travel_plans.overview(base), ("08",))))
    [receipt] = receipts.waiting()
    [trip] = travel.in_month("2026-12")
    values = [(k, v) for k, v in receipt.form.items() if k not in ("refuel_trips", "refuel_price")] + [("refuel_trips", str(trip.id))]
    with pytest.raises(ValueError, match="už používa iná cesta"):
        receipts.assign(receipt.row["id"], FormData([*values, ("refuel_price", "1.50")]))
    receipts.assign(receipt.row["id"], FormData([*values, ("refuel_price", "1,40")]))
    assert receipts.count() == 0 and travel.load(trip.id).fuel_prices == "1.40" and len(travel.load(trip.id).refuels) == 1


def test_deleted_receipt_no_longer_suggests_a_trip(jana, drive, offline):
    upload(jana, FUEL | {"city": "Košice", "issued_on": "2026-12-07"})
    base = form(jana, **drive)
    travel_plans.create(joined(base, sent(travel_plans.overview(base), ("08",))))
    receipts.delete(receipts.waiting()[0].row["id"])
    assert travel_plans.overview(base).extras == [] and len(travel.in_month("2026-12")[0].refuels) == 1


def test_changed_price_receipt_is_not_used(jana, drive, offline):
    from tests.test_receipts import FakeAI, found as read
    details = FUEL | {"issued_on": "2026-12-02"}
    upload(jana, details)
    base = form(jana, **drive)
    data = joined(base, sent(travel_plans.overview(base), ("08",)))
    receipts.read(FakeAI(read(**details | {"fuel_unit_price": "1.45", "total": "58"})), receipts.waiting()[0].row["id"])
    with pytest.raises(ValueError, match="medzitým zmenili"):
        travel_plans.create(data)
    assert travel.in_month("2026-12") == [] and receipts.count() == 1


def test_buttons_for_prices(client, jana, drive, vehicle, offline, monkeypatch):
    base = form(jana, **drive)
    page = client.post(URL, data=dict_of(base) | {"akcia": "dni"}).text
    assert 'value="ceny-urad"' in page and 'value="ceny-blocky"' in page and 'value="2026-12-08" >' in page
    refuel(vehicle, "2026-12-03", "1.50")
    filled_in = dict_of(base) | {"shown": travel_plans.fingerprint(base), "price_2026-12-01": "1,7", "price_2026-12-15": "1,8"}
    offline.clear()
    page = client.post(URL, data=filled_in | {"akcia": "ceny-blocky"}).text
    assert offline == [] and page.count("Z tankovania 03.12.2026") == 4
    assert 'name="price_2026-12-01" value="1,7"' in page and 'name="price_2026-12-15" value="1,50"' in page
    # marked is what had no price, not what the user left out
    assert 'value="2026-12-08" checked' in page and 'value="2026-12-15" >' in page
    key = travel_plans._refuels(str(vehicle), [])[0].key
    from_refuel = filled_in | {"price_2026-12-08": "1,50", "refuel_2026-12-08": key}
    page = client.post(URL, data=from_refuel | {"akcia": "ceny-urad"}).text
    assert OFFLINE in page and page.count("Z tankovania 03.12.2026") == 1 and 'name="price_2026-12-08" value="1,50"' in page
    week = fuel_prices.Week(date(2026, 11, 30), date(2026, 12, 31), {"CP_07202102": "1.555"})
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [week])
    page = client.post(URL, data=from_refuel | {"akcia": "ceny-urad"}).text
    assert "Z tankovania" not in page and page.count('value="1,555"') == 5


# ---------- marking of days and changes of more trips ----------

def test_weeks_weekends_and_days_before_the_agreement(client, jana, monkeypatch):
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [fuel_prices.Week(date(2026, 11, 30), date(2026, 12, 31), {"CP_07202102": "1.5"})])
    car = travel.save_vehicle(None, {"name": "Auto", "plate": "BL000XX", "person_id": str(jana), "kind": "car", "fuel": "petrol", "norm": "single",
                                     "consumption": "6", "agreed_on": "2026-12-08"})
    settings = form(jana, weekdays="0145", last="2026-12-13", transport="private_car", vehicle_id=str(car), km="190")
    found = travel_plans.overview(settings)
    assert [(label, [d.id[8:] for d in days]) for label, days in found.weeks] == [("30.11. – 04.12.2026", ["01", "04"]), ("07.12. – 11.12.2026", ["07", "08", "11"])]
    assert [d.id[8:] for d in found.weekends] == ["05", "12"]
    page = html.fromstring(client.post(URL, data=dict_of(settings) | {"akcia": "dni"}).text)
    assert page.xpath("//input[@name='days'][@checked]/@value") == ["2026-12-08", "2026-12-11"]
    assert page.text_content().count("Pred dohodou o používaní vozidla") == 4  # 1., 4., 5. and 7.


def months_trips(jana, *days, **values):
    return [travel.save(None, form(jana, starts_at=f"2026-12-{d}T07:00", ends_at=f"2026-12-{d}T15:00", **values)) for d in days]


def test_change_of_more_trips(client, jana, vehicle):
    ids = months_trips(jana, "01", "03", transport="private_car", vehicle_id=str(vehicle), km="190", fuel_source="statistics", fuel_prices="1,5")
    before = [travel.load(i).row for i in ids]
    answer = client.post("/p/firma/cesty/hromadne", data={"trips": [str(i) for i in ids], "akcia": "zmenit", "leaves_at": "06:30", "km": "200"})
    assert "Zmenené cesty: 2" in answer.text
    for old, new in zip(before, (travel.load(i).row for i in ids)):
        assert {k for k in new if new[k] != old[k]} - {"updated_at"} == {"starts_at", "km"}
        assert (new["starts_at"][11:], new["km"]) == ("06:30", 200)


def test_change_keeps_countries_refuellings_and_meals(client, jana, vehicle):
    values = {"transport": "private_car", "vehicle_id": str(vehicle), "km": "400", "fuel_source": "receipt", "refuel_on": "2026-12-01", "refuel_price": "1,4",
              "refuel_quantity": "40", "destination": "Brno", "country": "Česko", "abroad_to": "2026-12-01T14:00", "stay_country": "Česko",
              "stay_entered": "2026-12-01T08:00", "stay_rate": "600", "stay_currency": "CZK", "stay_exchange": "24,5", "pocket_percent": "10"}
    [trip_id] = months_trips(jana, "01", **values)
    travel.save_free_meals(travel.load(trip_id), {f"meal_{jana}_2026-12-01_lunch": "1"})
    old = travel.load(trip_id)
    travel.change_trips([old], {"purpose": "Školenie"})
    new = travel.load(trip_id)
    assert new.purpose == "Školenie" and new.total == old.total and new.stays == old.stays and new.free_meals == old.free_meals
    assert [r["id"] for r in new.refuels] == [r["id"] for r in old.refuels]


def test_change_or_delete_of_more_trips_is_all_or_nothing(client, jana):
    first, second = months_trips(jana, "01", "03")
    bulk = lambda ids, **values: client.post("/p/firma/cesty/hromadne", data={"trips": [str(i) for i in ids], "mesiac": "2026-12"} | values).text  # noqa: E731
    november = travel.save(None, form(jana, starts_at="2026-11-10T07:00", ends_at="2026-11-10T15:00"))
    travel.close("2026-11")
    assert "uzavretý" in bulk([first, november], akcia="zmenit", purpose="Iné") and travel.load(first).purpose == "Servis"
    assert "uzavretý" in bulk([first, november], akcia="zmazat") and travel.load(first)
    assert "iba pri súkromnom vozidle" in bulk([first], akcia="zmenit", km="10")
    assert "aspoň jeden údaj" in bulk([first], akcia="zmenit") and "aspoň jednu cestu" in bulk([], akcia="zmazat")
    assert "01.12.2026" in bulk([second, first], akcia="zmenit", returns_at="05:00") and travel.load(second).ends_at == "2026-12-03T15:00"
    assert "Zmazané cesty: 2" in bulk([first, second], akcia="zmazat") and travel.in_month("2026-12") == []


# ---------- more routes in one plan ----------

def add_route(destination, **values):
    return str(travel.save_route(None, {"origin": "Stupava", "destination": destination, "priority": "2"} | values))


def test_another_route_on_some_days(client, jana, vehicle, monkeypatch):
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [fuel_prices.Week(date(2026, 11, 30), date(2026, 12, 31), {"CP_07202102": "1.5"})])
    zilina = add_route("Žilina", vehicle_id=str(vehicle), km="400", purpose="Dodávka", leaves_at="05:30", returns_at="18:00")
    settings = form(jana, weekdays="012", last="2026-12-09", route_0=zilina, route_2=zilina, route_4=zilina)  # the main one by another transport
    page = client.post(URL, data=dict_of(settings) | {"akcia": "dni"}).text
    assert "Stupava – Žilina" in page and "Stupava – Nitra" in page
    found = travel_plans.overview(settings)
    chosen = [d.id[8:] for d in found.days]
    assert travel_plans.create(joined(settings, filled(found, chosen, **{"purpose_2026-12-09": "Školenie"}))) == 5
    assert [(t.starts_at[8:], t.ends_at[11:], t.destination, t.transport, t.km, t.purpose) for t in travel.in_month("2026-12")] == [
        ("01T07:00", "15:00", "Nitra", "other", 0, "Servis"), ("02T05:30", "18:00", "Žilina", "private_car", 400, "Dodávka"),
        ("07T05:30", "18:00", "Žilina", "private_car", 400, "Dodávka"), ("08T07:00", "15:00", "Nitra", "other", 0, "Servis"),
        ("09T05:30", "18:00", "Žilina", "private_car", 400, "Školenie")]
    [plan] = travel_plans.plans()
    assert plan["destinations"] == ["Nitra", "Žilina"] and plan["settings"]["route_4"] == ""  # no trips on Fridays
    assert client.get(f"{URL}?pouzit={plan['id']}").text.count(f'value="{zilina}" selected') == 2
    travel.delete_route(int(zilina))
    assert "Skontroluj dni: pondelok, streda" in client.get(f"{URL}?pouzit={plan['id']}").text
    with pytest.raises(ValueError, match="pondelok už neexistuje"):
        travel_plans.propose(form(jana, weekdays="0", route_0=zilina))


def test_purpose_of_one_day_cannot_be_empty(jana):
    with pytest.raises(ValueError, match="01.12.2026: Účel"):
        travel_plans.create(form(jana, days=("2026-12-01",), **{"purpose_2026-12-01": " "}))


def test_route_abroad_among_others(jana):
    vienna = add_route("Viedeň", country="Rakúsko", border_out="07:30", border_back="14:30")
    [monday, tuesday] = travel_plans.propose(form(jana, weekdays="01", first="2026-12-07", last="2026-12-08", route_0=vienna))
    assert [monday.values[k] for k in ("country", "stay_entered", "abroad_to", "pocket_percent")] == [
        "Rakúsko", "2026-12-07T07:30", "2026-12-07T14:30", db.get_settings()["travel_pocket_percent"]]
    assert tuesday.values["country"] == ""
    abroad = {"destination": "Brno", "country": "Rakúsko", "border_out": "07:10", "border_back": "14:10", "abroad_rate": "40", "pocket_percent": "5"}
    graz = add_route("Graz", country="Rakúsko")
    [row] = travel_plans.propose(form(jana, weekdays="0", first="2026-12-07", last="2026-12-07", route_0=graz, **abroad))
    assert (row.values["stay_entered"][11:], row.values["stay_rate"]) == ("07:10", "40")  # the same country
    with pytest.raises(ValueError, match="Stupava – Graz: Odchod zo SR: zadaj čas"):
        travel_plans.propose(form(jana, weekdays="0", route_0=graz))


def test_changed_route_needs_a_new_look(client, jana):
    route = add_route("Žilina")
    settings = form(jana, route_1=route)
    before = travel_plans.fingerprint(settings)
    travel.save_route(int(route), {"origin": "Stupava", "destination": "Martin", "priority": "2"})
    page = client.post(URL, data=dict_of(joined(settings, [("days", "2026-12-01")])) | {"akcia": "vytvorit", "shown": before}).text
    assert "Nastavenie sa zmenilo" in page and travel.in_month("2026-12") == []


def test_receipts_and_prices_follow_the_route_of_the_day(jana, vehicle, offline):
    other = travel.save_vehicle(None, {"name": "Octavia", "plate": "BA333ZZ", "person_id": str(jana), "kind": "car", "fuel": "diesel",
                                       "norm": "single", "consumption": "5", "agreed_on": "2026-01-01"})
    refuel(vehicle, "2026-11-20", "1,40")
    refuel(other, "2026-11-21", "1,30")
    zilina = add_route("Žilina", vehicle_id=str(other), km="400")
    upload(jana, {"issued_on": "2026-12-01", "city": "Žilina"})
    found = travel_plans.overview(form(jana, weekdays="12", last="2026-12-02", transport="private_car", vehicle_id=str(vehicle), km="190", route_1=zilina))
    assert [(d.price, len(d.receipts), d.conflict) for d in found.days] == [("1,30", 1, ""), ("1,40", 0, "")]


def test_route_saved_without_its_country_is_not_a_trip_in_slovakia(jana):
    wien = add_route("Wien")
    with pytest.raises(ValueError, match="Stupava – Wien: Odchod zo SR: zadaj čas"):
        travel_plans.propose(form(jana, weekdays="0", route_0=wien))
