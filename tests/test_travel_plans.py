from datetime import date, timedelta

import pytest
from starlette.datastructures import FormData

from app import db, fuel_prices, holidays, logbook, profiles, travel, travel_plans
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
    ({"transport": ""}, "Doprava"), ({"transport": "private_car"}, "Vozidlo"), ({"foreign": "1", "border_out": "09:00", "border_back": "14:00"}, "Krajina"),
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
    travel_plans.create(form(jana, weekdays="0", free=("sk", "at"), days=("2026-12-07",), destination="Viedeň", foreign="1", country="Rakúsko",
                             abroad_rate="45", border_out="08:15", border_back="13:45"))
    [trip] = travel.in_month("2026-12")
    assert (trip.abroad_from, trip.abroad_to, trip.country) == ("2026-12-07T08:15", "2026-12-07T13:45", "Rakúsko")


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
