from datetime import date, timedelta
from decimal import Decimal as D

import pytest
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
