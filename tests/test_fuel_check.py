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
