import json
from datetime import date

import pytest
from starlette.datastructures import FormData

from app import db, fuel_prices, profiles, travel
from app.main import app
from tests.web_client import FormClient

E95, E98, DIESEL, AC, DC = "CP_07202102", "CP_07202103", "CP_07202105", "CP_07202113", "CP_07202114"


def row(start, end, code, value):
    return {"e_datefrom_code": start, "e_dateto_code": end, "e_coicop_code": code, "value": value}


@pytest.fixture
def office(monkeypatch):
    """What the office publishes, by year. Counts the downloads."""
    years = {2025: [row("22.12.2025", "28.12.2025", E95, "1.449")],
             2026: [row("7.12.2026", "13.12.2026", E95, "1.542"), row("7.12.2026", "13.12.2026", E98, "1.737"),
                    row("7.12.2026", "13.12.2026", AC, "0.410"), row("7.12.2026", "13.12.2026", DC, "0.590"),
                    row("7.12.2026", "13.12.2026", DIESEL, "."), row("29.12.2025", "4.1.2026", E95, "1.450")], 2027: []}
    asked = []

    def download(year):
        asked.append(year)
        return years[year]
    monkeypatch.setattr(fuel_prices, "_cache", {})
    monkeypatch.setattr(fuel_prices, "_download", download)
    return asked


def test_price_of_the_week_when_the_trip_starts(office):
    for day in (7, 13):
        found = fuel_prices.on_day("petrol", date(2026, 12, day))
        assert found["chosen"] == "1,542" and found["week"] == "07.12. – 13.12.2026"
        assert [o["price"] for o in found["options"]] == ["1,542", "1,737"]
    assert office == [2026]
    assert fuel_prices.on_day("petrol", date(2025, 12, 30))["chosen"] == "1,450"  # the first week of 2026


def test_electricity_has_no_usual_price(office):
    found = fuel_prices.on_day("electricity", date(2026, 12, 10))
    assert found["chosen"] == "" and len(found["options"]) == 2


@pytest.mark.parametrize("fuel, day, message", [
    ("petrol", date(2026, 12, 14), "posledná je za týždeň do 13.12.2026"),
    ("petrol", date(2027, 1, 5), "posledná je za týždeň do 13.12.2026"),
    ("diesel", date(2026, 12, 10), "úrad nemá"),
    ("petrol", date(2026, 6, 1), "úrad nemá"),
])
def test_missing_price_is_not_guessed(office, fuel, day, message):
    with pytest.raises(fuel_prices.PriceError, match=message):
        fuel_prices.on_day(fuel, day)


@pytest.mark.parametrize("answer", [OSError("offline"), json.JSONDecodeError("x", "", 0), [{"value": "1"}], [row("x", "y", E95, "1")], ["text"]])
def test_broken_answer_is_explained_and_not_remembered(monkeypatch, answer):
    def download(year):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(fuel_prices, "_cache", {})
    monkeypatch.setattr(fuel_prices, "_download", download)
    with pytest.raises(fuel_prices.PriceError, match="zadaj ručne"):
        fuel_prices.on_day("petrol", date(2026, 12, 10))
    assert fuel_prices._cache == {}


def test_price_for_the_form(tmp_path, monkeypatch, office):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    token = db.use(profiles.create("Firma", "firma").path)
    try:
        person = travel.save_person(None, {"name": "Jana Vymyslená", "role": "employee"})
        car = travel.save_vehicle(None, {"person_id": str(person), "name": "Auto", "plate": "BL000XX", "kind": "car", "fuel": "petrol",
                                         "norm": "single", "consumption": "6"})
    finally:
        db.release(token)
    client = FormClient(app, base_url="http://127.0.0.1")
    url = f"/p/firma/cesty/cena-paliva?vozidlo={car}&den="
    assert client.get(url + "2026-12-10").json()["chosen"] == "1,542"
    assert "ešte nezverejnil" in client.get(url + "2026-12-20").json()["error"]
    assert client.get("/p/firma/cesty/cena-paliva?vozidlo=99&den=2026-12-10").status_code == 404


def test_failure_is_remembered_for_a_short_time(monkeypatch):
    asked, now = [], [1000.0]

    def download(year):
        asked.append(year)
        raise OSError("offline")
    monkeypatch.setattr(fuel_prices, "_cache", {})
    monkeypatch.setattr(fuel_prices, "_download", download)
    monkeypatch.setattr(fuel_prices.time, "monotonic", lambda: now[0])

    def fails(year=2026):
        with pytest.raises(fuel_prices.PriceError, match="nepodarilo načítať"):
            fuel_prices.weeks(year)
    fails(), fails(), fails(2025)  # an office that does not answer has no other year either
    assert asked == [2026]
    now[0] += fuel_prices.FAILED_TTL
    fails()
    fuel_prices.retry()
    fails()
    assert asked == [2026] * 3


def test_last_refuelling_when_the_office_is_down(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(fuel_prices, "_cache", {})
    monkeypatch.setattr(fuel_prices, "_download", lambda year: (_ for _ in ()).throw(OSError("offline")))
    token = db.use(profiles.create("Firma", "firma").path)
    try:
        person = travel.save_person(None, {"name": "Jana Vymyslená", "role": "employee"})
        car = travel.save_vehicle(None, {"person_id": str(person), "name": "Auto", "plate": "BL000XX", "kind": "car", "fuel": "petrol",
                                         "norm": "single", "consumption": "6"})
        travel.save(None, FormData([("starts_at", "2026-11-10T08:00"), ("ends_at", "2026-11-10T16:00"), ("origin", "Nitra"), ("destination", "Trnava"),
                                    ("purpose", "Servis"), ("transport", "private_car"), ("vehicle_id", str(car)), ("km", "100"), ("crew", str(person)),
                                    ("fuel_source", "receipt"), ("refuel_on", "2026-11-10"), ("refuel_price", "1,4"), ("refuel_quantity", "40")]))
    finally:
        db.release(token)
    client = FormClient(app, base_url="http://127.0.0.1")
    url = f"/p/firma/cesty/cena-paliva?vozidlo={car}&den="
    after, before = client.get(url + "2026-12-10").json(), client.get(url + "2026-11-01").json()
    assert after["error"] and after["refuels"] == [{"box": "refuels", "id": 1, "label": "10.11.2026 po 1,4 €"}]
    assert before["refuels"] == []  # a later one does not prove the price
