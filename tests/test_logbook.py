import io
import zipfile
from datetime import date, datetime

import pytest
from lxml import etree
from starlette.datastructures import FormData

from app import db, logbook, profiles, receipts, travel, xlsx
from app.main import app
from tests.web_client import FormClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    token = db.use(profiles.create("Firma", "firma").path)
    db.save_settings({"company_name": "Firma s.r.o.", "company_ico": "12345678"})
    yield FormClient(app, base_url="http://127.0.0.1")
    db.release(token)


@pytest.fixture
def jana(client):
    return travel.save_person(None, {"name": "Jana Vymyslená", "role": "employee"})


@pytest.fixture
def car(client):
    return logbook.save_car(None, {"name": "Škoda Superb", "plate": "ba 111xx", "vin": "TMBZZZ3T0B9000001", "started_on": "2026-11-01",
                                   "started_km": "10 000"})


def ride(car, driver, day="2026-11-10", start="08:00", end="09:00", km=(10000, 10095), **values):
    return {"car_id": str(car), "driver_id": str(driver), "starts_at": f"{day}T{start}", "ends_at": f"{day}T{end}", "origin": "Bratislava",
            "destination": "Nitra", "purpose": "Servis", "km_start": str(km[0]), "km_end": str(km[1])} | values


def trip(person, **values):
    return travel.save(None, FormData([*({"starts_at": "2026-11-10T07:00", "ends_at": "2026-11-10T17:00", "origin": "Bratislava", "destination": "Nitra",
                                          "purpose": "Servis", "transport": "company_car"} | values).items(), ("crew", str(person))]))


def stop(place, km, day="2026-11-10", time="", left=""):
    return {"stop_place": place, "stop_date": day, "stop_time": time, "stop_km": km, "stop_left": left}


def test_private_kilometres_are_shown_and_not_a_mistake(jana, car):
    logbook.save_ride(None, ride(car, jana))
    logbook.save_ride(None, ride(car, jana, day="2026-11-12", km=(10130, 10200)))
    logbook.save_ride(None, ride(car, jana, day="2026-12-01", km=(10200, 10210)))
    book = logbook.month(car, "2026-11")
    assert (book["km"], book["outside"], book["odometer"], book["to_check"]) == (165, 35, 10200, 0)
    assert [r["number"] for r in logbook.rides(car)] == [1, 2, 3]
    assert logbook.month(car, "2026-10")["odometer"] == 10000 and logbook.cars()[0]["km"] == 10210


def test_warnings(jana, car):
    logbook.save_ride(None, ride(car, jana, day="2026-10-31"))
    logbook.save_ride(None, ride(car, jana, start="08:00", end="10:00", km=(10095, 10200)))
    logbook.save_ride(None, ride(car, jana, start="09:00", end="11:00", km=(10150, 10300)))
    assert ["".join(r["warnings"])[:25] for r in logbook.rides(car)] == ["Jazda je pred začiatkom e", "", "Tachometer pred jazdou je"]
    assert "prekrýva" in "".join(logbook.rides(car)[2]["warnings"])


@pytest.mark.parametrize("values, error", [
    ({"km_end": "10000"}, "vyšší"), ({"km_end": "10000,5"}, "celé kilometre"), ({"km_end": ""}, "číslo z tachometra"),
    ({"ends_at": "2026-11-10T07:00"}, "po jej začiatku"), ({"ends_at": "2026-11-13T07:00"}, "rozdeľ"), ({"purpose": " "}, "Účel"),
    ({"driver_id": "99"}, "Vodič"), ({"car_id": "99"}, "Služobné vozidlo"),
])
def test_refused_rides(jana, car, values, error):
    with pytest.raises(ValueError, match=error):
        logbook.save_ride(None, ride(car, jana) | values)


def test_vin():
    with pytest.raises(ValueError, match="17 znakov"):
        logbook.save_car(None, {"name": "Auto", "plate": "BA", "vin": "TMBOOO"})


def test_trip_there_and_back(client, jana, car):
    trip_id = trip(jana)
    assert any("knihe jázd" in w for w in travel.load(trip_id).warnings)
    page = client.get(f"/p/firma/cesty/{trip_id}").text
    assert 'data-km_start value="10000"' in page
    form = {"car_id": car, "driver_id": jana, "km_start": "10000", "km_end": "10190"} | stop("Nitra", "10095", time="08:20", left="08:00")
    refused = client.post(f"/p/firma/cesty/{trip_id}/jazdy", data=form).text
    assert "Odchod musí byť po príchode" in refused and 'data-km_there value="10095"' in refused and logbook.rides(car) == []
    assert "Jazdy sú v knihe jázd" in client.post(f"/p/firma/cesty/{trip_id}/jazdy", data=form | {"stop_left": "15:40"}).text
    assert [(r["origin"], r["destination"], r["starts_at"][11:], r["km"], r["warnings"]) for r in logbook.rides(car)] == [
        ("Bratislava", "Nitra", "07:00", 95, []), ("Nitra", "Bratislava", "15:40", 95, [])]
    assert travel.load(trip_id).warnings == []
    travel_page = client.get("/p/firma/cesty/kniha-jazd?mesiac=2026-11").text
    assert "Bratislava – Nitra" in travel_page and f"/cesty/{trip_id}\"" in travel_page
    assert "môžeš ho iba archivovať" in client.post(f"/p/firma/cesty/sluzobne/{car}/zmazat").text


def trip_form(car, driver, first, last, *places):
    return FormData([("car_id", str(car)), ("driver_id", str(driver)), ("km_start", str(first)), ("km_end", str(last)),
                     *(pair for place in places for pair in place.items())])


def test_more_stops_without_times(client, jana, car):
    found = travel.load(trip(jana, ends_at="2026-11-12T17:00"))
    logbook.add_trip_rides(found, trip_form(car, jana, 10000, 10400, stop("Nitra", "10095"), stop("Zvolen", "10200", left="16:00"),
                                            stop("Žilina", "10300", day="2026-11-11", time="18:00", left="13:00")))
    assert [(r["origin"], r["destination"], r["starts_at"], r["ends_at"], r["km"], r["warnings"]) for r in logbook.rides(car)] == [
        ("Bratislava", "Nitra", "2026-11-10T07:00", "2026-11-10", 95, []), ("Nitra", "Zvolen", "2026-11-10", "2026-11-10", 105, []),
        ("Zvolen", "Žilina", "2026-11-11T16:00", "2026-11-11T18:00", 100, []), ("Žilina", "Bratislava", "2026-11-12T13:00", "2026-11-12T17:00", 100, [])]
    assert logbook.cars()[0]["km"] == 10400
    page = client.get("/p/firma/cesty/kniha-jazd?mesiac=2026-11").text
    assert "10.11.2026 00:00" not in page and 'name="starts_at_time" value=""' in page
    assert client.get(f"/p/firma/cesty/kniha-jazd/export?auto={car}&rok=2026").status_code == 200
    second = logbook.rides(car)[1]
    logbook.save_ride(second["id"], {k: str(v) for k, v in second.items()} | {"starts_at_time": "10:00", "ends_at_time": "12:00"})
    assert logbook.rides(car)[1]["ends_at"] == "2026-11-10T12:00"


def test_ride_over_midnight(jana, car):
    found = travel.load(trip(jana, ends_at="2026-11-11T01:00"))
    logbook.add_trip_rides(found, trip_form(car, jana, 10000, 10190, stop("Nitra", "10095", time="08:20", left="23:30")))
    assert logbook.rides(car)[1]["starts_at"] == "2026-11-10T23:30"


@pytest.mark.parametrize("places, error", [
    ([], "aspoň jeden cieľ"), ([stop("Nitra", "10190")], "Nitra – Bratislava: Tachometer"), ([stop("", "10095")], "Kam"),
    ([stop("Nitra", "10095", day="")], "zadaj dátum"), ([stop("Nitra", "10095", day="2026-11-11")], "najneskôr s cestou"),
    ([stop("Nitra", "10095", time="06:00")], "po jej začiatku"), ([stop("Nitra", "10095", left="18:00")], "po jej začiatku|po príchode"),
    ([stop("Nitra", "10095"), stop("Zvolen", "10050")], "Nitra – Zvolen: Tachometer"),
])
def test_refused_stops(jana, car, places, error):
    with pytest.raises(ValueError, match=error):
        logbook.add_trip_rides(travel.load(trip(jana)), trip_form(car, jana, 10000, 10190, *places))
    assert logbook.rides(car) == []


def test_pages_and_closed_month(client, jana, car):
    url = "/p/firma/cesty/kniha-jazd"
    refused = client.post(f"{url}/jazdy", data=ride(car, jana, purpose="")).text
    assert "Účel jazdy: vyplň údaj" in refused and 'value="2026-11-10"' in refused and 'value="08:00"' in refused and "november 2026" in refused
    assert "Jazda bola uložená" in client.post(f"{url}/jazdy", data=ride(car, jana)).text
    [saved] = logbook.rides(car)
    assert "Jazda bola uložená" in client.post(f"{url}/jazdy/{saved['id']}", data=ride(car, jana, km=(10000, 10100))).text
    travel.close("2026-11")
    assert "uzavretý" in client.post(f"{url}/jazdy/{saved['id']}", data=ride(car, jana)).text
    assert "uzavretý" in client.post(f"{url}/jazdy/{saved['id']}/zmazat").text
    assert logbook.rides(car)[0]["km"] == 100
    cost = {"car_id": car, "kind": "fuel", "issued_on": "2026-11-10", "amount": "60"}
    assert "uzavretý" in client.post(f"{url}/doklady", data=cost).text and logbook.costs(car, "2026") == []
    assert client.get(f"{url}?auto=99").status_code == 404 and client.get(f"{url}?mesiac=x").status_code == 404


def waiting_fuel(payer=None, **changes):
    found = {"kind": "fuel", "merchant": "Pumpa Test", "city": "Nitra", "issued_on": "2026-11-10", "issued_at": "09:00", "total": "61.50", "currency": "EUR",
             "fuel": "diesel", "fuel_quantity": "41", "fuel_unit_price": "1.5", "plate": "BA111XX"} | changes
    return travel.write("travel_receipts", None, {"person_id": payer, "state": "read", "found_json": db.dumps(found), "filename": "b.pdf",
                                                  "mime": "application/pdf", "sha256": f"{changes}{payer}", "data": b"%PDF-1"})


def submit(receipt):
    return FormData([(k, v) for k, v in receipt.form.items() if k != "refuel_trips"])


def test_company_fuel_goes_to_the_logbook(client, jana, car):
    waiting_fuel()
    [receipt] = receipts.waiting()
    assert receipt.form["vehicle_id"] == f"car:{car}" and receipt.target == "služobné vozidlo" and not receipt.ready
    assert f'value="car:{car}" selected' in client.get("/p/firma/cesty/blocky").text
    receipts.assign(receipt.row["id"], submit(receipt))
    [cost] = logbook.costs(car, "2026-11")
    assert (cost["amount"], cost["quantity"], cost["trip_id"]) == ("61.50", "41", None)
    assert client.get(f"/p/firma/cesty/kniha-jazd/doklady/{cost['id']}").content == b"%PDF-1"
    assert "Škoda Superb" in client.get("/p/firma/cesty/blocky?priradene=1&rok=2026").text
    waiting_fuel(merchant="Iná")
    assert "už v knihe jázd" in receipts.waiting()[0].notes[0]


def test_fuel_paid_by_an_employee_needs_a_trip(jana, car):
    waiting_fuel(jana)
    [receipt] = receipts.waiting()
    with pytest.raises(ValueError, match="nepreplatí"):
        receipts.assign(receipt.row["id"], submit(receipt))
    other = trip(jana, transport="train")
    assert receipts.waiting()[0].form["trip_id"] == ""  # a train does not refuel
    travel.write("travel_trips", other, {"transport": "company_car"})
    [receipt] = receipts.waiting()
    assert receipt.target == "Nitra" and receipt.ready
    assert receipts.assign_ready([receipt.proposal]) == (1, [])
    [cost] = logbook.costs(car, "2026-11")
    assert cost["trip_id"] == other and cost["quantity"] == "41" and str(travel.load(other).total) != "0"


def test_new_trip_from_company_fuel(jana, car):
    receipt_id = waiting_fuel(jana)
    values, crew = receipts.trip_proposal(receipts.waiting(), "Bratislava")
    assert values["transport"] == "company_car" and "vehicle_id" not in values and crew == {jana}
    form = FormData([*(values | {"purpose": "Servis", f"amount_{receipt_id}": "61,50"}).items(), ("crew", str(jana)), ("receipts", str(receipt_id))])
    trip_id = receipts.create_trip(form)
    assert [c["trip_id"] for c in logbook.costs(car, "2026")] == [trip_id]


def test_export(client, jana, car, monkeypatch):
    logbook.save_ride(None, ride(car, jana, purpose="Servis <A&B>"))
    logbook.add_cost({"car_id": str(car), "kind": "service", "issued_on": "2026-11-11", "amount": "123", "net": "100"}, ("faktura.pdf", b"%PDF-9"))
    with pytest.raises(ValueError, match="už pri vozidle"):
        logbook.add_cost({"car_id": str(car), "kind": "service", "issued_on": "2026-11-11", "amount": "123"}, ("x.pdf", b"%PDF-9"))
    with pytest.raises(ValueError, match="nemôže byť vyššia"):
        logbook.add_cost({"car_id": str(car), "kind": "service", "issued_on": "2026-11-11", "amount": "1", "net": "2"})
    response = client.get(f"/p/firma/cesty/kniha-jazd/export?auto={car}&rok=2026")
    assert response.headers["content-type"] == xlsx.MIME and "kniha-jazd-BA-111XX-2026.xlsx" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
        assert z.testzip() is None
        for name in z.namelist():
            etree.fromstring(z.read(name))
        about, table, bought = (" ".join(etree.fromstring(z.read(f"xl/worksheets/sheet{n}.xml")).itertext()) for n in (1, 2, 3))
    assert "TMBZZZ3T0B9000001" in about and "november 2026" in about and "október" not in about
    assert "Servis <A&B>" in table and "46336.33333" in table and "10095" in table  # 10. 11. 2026 08:00
    assert "123" in bought and "100" in bought and "Servis, oprava" in bought


def test_dates_in_the_spreadsheet():
    data = zipfile.ZipFile(io.BytesIO(xlsx.build({"A": [["x"], [date(2026, 1, 1)], [datetime(2026, 12, 8, 9, 30)]]}))).read("xl/worksheets/sheet1.xml").decode()
    assert "<v>46023</v>" in data and "<v>46364.3958333333</v>" in data


# ---------- the odometer of many trips at once ----------

def fill(car, rows):
    return {"auto": str(car), "mesiac": "2026-11"} | {f"{k}_{trip}": v for trip, row in rows.items() for k, v in row.items()}


def filled(driver, first, **values):
    return {"km_start": str(first), "arrived": "08:20", "km_there": str(first + 95), "left": "15:40", "km_end": str(first + 190),
            "driver_id": str(driver)} | values


def test_many_trips_at_once(client, jana, car):
    url = "/p/firma/cesty/kniha-jazd"
    first, second, third = (trip(jana, starts_at=f"2026-11-{d}T07:00", ends_at=f"2026-11-{d}T17:00") for d in (10, 12, 17))
    trip(jana, starts_at="2026-11-18T07:00", ends_at="2026-11-18T17:00", transport="train")
    assert "bez tachometra v tomto mesiaci: 3" in client.get(f"{url}?mesiac=2026-11").text
    assert client.get(f"{url}/doplnit?auto={car}&mesiac=2026-11").text.count("fill-row") == 3
    wrong = {first: filled(jana, 10000), second: filled(jana, 10250, km_there="")}
    page = client.post(f"{url}/doplnit", data=fill(car, wrong)).text
    assert "Nitra 12.11.2026: Bratislava – Nitra: Tachometer po jazde" in page and 'value="10250"' in page and logbook.rides(car) == []
    right = {first: filled(jana, 10000), second: filled(jana, 10250), third: {"driver_id": str(jana), "arrived": "08:20", "left": "15:40"}}
    assert "zapísané do knihy jázd: 2" in client.post(f"{url}/doplnit", data=fill(car, right)).text
    assert [(r["starts_at"][8:], r["km_start"], r["km_end"], r["outside"], r["warnings"]) for r in logbook.rides(car)] == [
        ("10T07:00", 10000, 10095, 0, []), ("10T15:40", 10095, 10190, 0, []),
        ("12T07:00", 10250, 10345, 60, []), ("12T15:40", 10345, 10440, 0, [])]
    assert [t.id for t in logbook.trips_without_rides("2026-11")] == [third]
    assert "Vyplň aspoň jednu cestu" in client.post(f"{url}/doplnit", data=fill(car, right)).text  # sent twice
    assert len(logbook.rides(car)) == 4


def test_only_the_way_there_and_a_longer_trip(jana, car):
    one = trip(jana, ends_at="2026-11-12T17:00")
    logbook.add_many(car, "2026-11", fill(car, {one: filled(jana, 10000)}))
    assert [r["starts_at"] for r in logbook.rides(car)] == ["2026-11-10T07:00", "2026-11-12T15:40"]
    two = trip(jana, starts_at="2026-11-20T07:00", ends_at="2026-11-20T17:00")
    logbook.add_many(car, "2026-11", fill(car, {two: filled(jana, 10190, left="", km_end="")}))
    assert len(logbook.trip_rides(two)) == 1


def test_trips_that_have_not_ended_wait(jana, car):
    trip(jana, starts_at="2099-11-10T07:00", ends_at="2099-11-10T17:00")
    assert logbook.trips_without_rides("2099-11") == []
