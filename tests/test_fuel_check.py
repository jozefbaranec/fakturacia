from datetime import date, timedelta

import pytest
from starlette.datastructures import FormData

from app import db, fuel_check, profiles, travel
from app.main import app
from tests.web_client import FormClient

YEAR = date.today().year - 1


@pytest.fixture
def jana(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    token = db.use(profiles.create("Firma", "firma").path)
    yield travel.save_person(None, {"name": "Jana Vymyslená", "role": "employee"})
    db.release(token)


@pytest.fixture
def car(jana):
    return travel.save_vehicle(None, {"person_id": str(jana), "name": "Auto", "plate": "BL000XX", "kind": "car", "fuel": "petrol", "norm": "single",
                                      "consumption": "7", "agreed_on": f"{YEAR}-01-01"})


def trip(jana, car, day, km, **values):
    return travel.save(None, FormData({"starts_at": f"{day}T08:00", "ends_at": f"{day}T18:00", "origin": "Trnava", "destination": "Žilina", "purpose": "Servis",
                                       "transport": "private_car", "vehicle_id": str(car), "km": str(km), "fuel_source": "statistics", "fuel_prices": "1,5",
                                       "crew": str(jana)} | values))


def refuel(car, day, quantity):
    travel.add_refuel(FormData({"vehicle_id": str(car), "refuel_on": day, "refuel_price": "1,5", "refuel_quantity": quantity}))


def uses(**options):
    return fuel_check.of_trips([t for m in travel.in_year(str(YEAR)) for t in m.trips], **options)


def test_more_km_than_the_fuel_allows(jana, car):
    trip(jana, car, f"{YEAR}-05-10", 2500)
    trip(jana, car, f"{YEAR}-06-10", 2500)
    refuel(car, f"{YEAR}-04-20", "100")  # before the first trip, could have been in the tank
    refuel(car, f"{YEAR}-06-01", "100")
    refuel(car, f"{YEAR}-06-11", "500")  # after the last one
    refuel(car, f"{YEAR}-03-01", "500")
    [use] = uses()
    assert (use.km, use.bought, use.enough_for, use.short) == (5000, 200, 2850, True)
    client = FormClient(app, base_url="http://127.0.0.1")
    page = client.get(f"/p/firma/cesty?year={YEAR}").text
    assert "výrazne viac kilometrov" in page and "orientačný" in page and "2850 km" in page
    assert client.post(f"/p/firma/cesty/mesiac/{YEAR}-05/uzavriet").status_code == 200 and travel.is_closed(f"{YEAR}-05")


@pytest.mark.parametrize("km, quantity, short", [(1000, "65", False), (1000, "35", False), (1100, "35", True), (3000, "180", False), (900, None, False)])
def test_small_differences_and_no_fuel_are_not_a_warning(jana, car, km, quantity, short):
    trip(jana, car, f"{YEAR}-05-10", km)
    if quantity:
        refuel(car, f"{YEAR}-05-10", quantity)
    [use] = uses()
    assert use.short is short


def test_only_trips_by_the_private_vehicle_that_took_place(jana, car):
    peter = travel.save_person(None, {"name": "Peter Vymyslený", "role": "employee"})
    trip(jana, car, f"{YEAR}-05-10", 300)
    trip(jana, car, f"{YEAR}-05-12", 0, transport="other")
    planned = (date.today() + timedelta(days=5)).isoformat()
    later = travel.load(trip(jana, car, planned, 900))
    assert [u.km for u in uses()] == [300] and fuel_check.of_trips([later]) == []
    assert uses(person_id=peter) == [] and len(uses(person_id=jana)) == 1


# ---------- trips that may have been forgotten ----------

@pytest.fixture
def gap_year(jana, car):
    """Between 2026-03-02 and 2026-03-13 50 l were used, the trips have 400 km."""
    refuel(car, "2026-03-02", "40")
    refuel(car, "2026-03-13", "50")
    for day in ("03", "04", "05", "06"):
        trip(jana, car, f"2026-03-{day}", 100)
    return car


def route(**values):
    return travel.save_route(None, FormData({"priority": "2", "origin": "Trnava", "destination": "Žilina", "purpose": "Servis", "km": "300"} | values))


def test_spare_fuel_between_two_refuellings(jana, gap_year):
    fits, other = route(), travel.save_vehicle(None, {"person_id": str(jana), "name": "Iné", "plate": "BL111XX", "kind": "car", "fuel": "petrol",
                                                      "norm": "single", "consumption": "5"})
    route(destination="Košice", km="800")
    route(destination="Nitra", km="")                          # unknown distance
    route(destination="Brno", km="250", vehicle_id=str(other))
    [gap] = fuel_check.gaps("2026")
    assert (gap.enough_for, gap.km, gap.spare) == (710, 400, 310)
    assert [d.day for d in gap.free] == [9, 10, 11, 12, 13]
    assert [r["id"] for r in gap.routes] == [fits]
    assert fuel_check.gaps("2025") == []


def test_days_that_are_not_free(jana, gap_year):
    trip(jana, gap_year, "2026-03-09", 0, transport="other")   # the owner was elsewhere without the car
    [gap] = fuel_check.gaps("2026")
    assert [d.day for d in gap.free] == [10, 11, 12, 13] and gap.spare == 310
    peter = travel.save_person(None, {"name": "Peter Vymyslený", "role": "employee"})
    assert fuel_check.gaps("2026", peter) == [] and len(fuel_check.gaps("2026", jana)) == 1
    travel.close("2026-03")
    assert fuel_check.gaps("2026") == []


def test_holidays_are_not_offered(car):
    refuel(car, "2026-04-02", "40")
    refuel(car, "2026-04-07", "40")
    [gap] = fuel_check.gaps("2026")
    assert gap.free == [date(2026, 4, 7)]  # Easter


def test_small_reserve_and_single_refuelling_are_not_shown(jana, car):
    refuel(car, "2026-03-13", "50")
    assert fuel_check.gaps("2026") == []
    refuel(car, "2026-03-02", "40")
    trip(jana, car, "2026-03-13", 620)  # on the day of the refuelling counts to the time before it
    assert fuel_check.gaps("2026") == []


def test_longer_trip_is_spread_over_refuellings(jana, car):
    for day in ("02", "04", "13"):
        refuel(car, f"2026-03-{day}", "50")
    trip(jana, car, "2026-03-03", 400, ends_at="2026-03-06T18:00")
    assert [(g.last.day, g.km) for g in fuel_check.gaps("2026")] == [(13, 200)]  # in the first one there is no free day


def test_forgotten_trip_is_created_only_by_the_user(jana, gap_year):
    fits = route(leaves_at="07:15", returns_at="17:30")
    client = FormClient(app, base_url="http://127.0.0.1")
    page = client.get("/p/firma/cesty?year=2026").text
    assert "Zostáva približne <b>310 km</b>" in page and "nie sú dôkazom" in page and f'<option value="{fits}">Trnava – Žilina, 300 km' in page
    before = len(travel.in_month("2026-03"))

    form = client.get(f"/p/firma/cesty/nova?vozidlo={gap_year}&den=2026-03-10&trasa={fits}").text
    assert 'value="2026-03-10T07:15"' in form and 'value="2026-03-10T17:30"' in form and 'value="Servis"' in form
    assert 'name="took_place" value="1" required>' in form
    empty = client.get(f"/p/firma/cesty/nova?vozidlo={gap_year}&den=2026-03-10&trasa=").text
    assert 'name="destination" value=""' in empty and 'name="purpose" value=""' in empty
    assert client.get(f"/p/firma/cesty/nova?vozidlo={gap_year}&den=2026-03-10&trasa=999").status_code == 404
    assert 'name="took_place"' not in client.get("/p/firma/cesty/nova").text
    assert len(travel.in_month("2026-03")) == before

    data = {"starts_at": "2026-03-10T07:15", "ends_at": "2026-03-10T17:30", "origin": "Trnava", "destination": "Žilina", "purpose": "Servis",
            "transport": "private_car", "vehicle_id": str(gap_year), "km": "300", "fuel_source": "statistics", "fuel_prices": "1,5", "crew": str(jana), "reminded": "1"}
    refused = client.post("/p/firma/cesty/nova", data=data).text
    assert "Potvrď, že sa cesta" in refused and 'name="took_place"' in refused and len(travel.in_month("2026-03")) == before
    client.post("/p/firma/cesty/nova", data=data | {"took_place": "1"})
    assert len(travel.in_month("2026-03")) == before + 1 and fuel_check.gaps("2026") == []


def test_foreign_route_fills_in_the_border(jana, gap_year):
    brno = route(destination="Brno", country="Česko", km="250", border_out="09:10", border_back="15:20")
    page = FormClient(app, base_url="http://127.0.0.1").get(f"/p/firma/cesty/nova?vozidlo={gap_year}&den=2026-03-10&trasa={brno}").text
    assert 'name="stay_entered" value="2026-03-10T09:10"' in page and 'name="abroad_to" value="2026-03-10T15:20"' in page
