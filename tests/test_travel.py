import io
import re
import shutil
import subprocess
from datetime import date, datetime
from decimal import Decimal as D

import pypdf
import pytest
from lxml import html
from PIL import Image
from starlette.datastructures import FormData

from app import backups, db, mailer, pdf, profiles, travel
from app import travel_rules as rules
from app.main import app
from tests.web_client import FormClient

RATES = rules.PUBLISHED


def t(text):
    return datetime.fromisoformat(text)


# ---------- the act ----------

@pytest.mark.parametrize("end, expected", [
    ("12:59", "0"), ("13:00", "9.80"), ("20:00", "9.80"), ("20:01", "14.60"),
])
def test_domestic_bands(end, expected):
    [day] = rules.allowance(t("2026-12-10T08:00"), t(f"2026-12-10T{end}"), RATES)
    assert day.meals == D(expected)


def test_over_18_hours_and_every_day_has_its_own_band():
    days = rules.allowance(t("2026-12-10T06:00"), t("2026-12-12T04:00"), RATES)
    assert [d.meals for d in days] == [D("14.60"), D("21.70"), D("0")]  # 18, 24 and 4 hours


def test_trip_ending_at_midnight_does_not_touch_the_next_day():
    assert len(rules.allowance(t("2026-12-10T06:00"), t("2026-12-11T00:00"), RATES)) == 1


def test_rates_change_during_a_trip():
    days = rules.allowance(t("2026-11-30T00:00"), t("2026-12-02T00:00"), RATES)
    assert [d.meals for d in days] == [D("20.60"), D("21.70")]


def test_older_trips_are_refused():
    with pytest.raises(ValueError, match="01.12.2025"):
        rules.rates_on("2025-11-30", RATES)


def test_free_meals_are_counted_from_the_highest_band():
    def meals(*free):
        return rules.allowance(t("2026-12-10T08:00"), t("2026-12-10T16:00"), RATES,
                               free_meals={date(2026, 12, 10): set(free)})[0].meals
    assert meals(rules.BREAKFAST) == D("4.38")  # 9.80 - 5.425, rounded up
    assert meals(rules.LUNCH) == D("1.12")
    assert meals(*rules.MEALS) == 0


def test_abroad():
    abroad = rules.Abroad((rules.Stay("Nemecko", t("2026-12-10T10:00"), D("45")),), t("2026-12-12T06:00"), D("40"))
    days = rules.allowance(t("2026-12-10T04:00"), t("2026-12-12T12:00"), RATES, abroad=abroad,
                           free_meals={date(2026, 12, 11): {rules.BREAKFAST}})
    assert [(d.meals, d.meals_abroad, d.pocket) for d in days] == [
        (D("9.80"), D("45.00"), D("18.00")),   # 6 hours at home, 14 abroad
        (D("0"), D("33.75"), D("18.00")),      # pocket money is not reduced
        (D("9.80"), D("11.25"), D("4.50")),    # 6 abroad, 6 at home
    ]


def vehicle(**changes):
    return {"kind": "car", "fuel": "petrol", "norm": "single", "consumption": "6", "consumption_special": ""} | changes


def drive(km=100, special=0, prices=("1.5",), trailer=False, day="2026-12-10", **changes):
    return rules.drive(vehicle(**changes), day=day, km=km, special_km=special, prices=[D(p) for p in prices],
                       trailer=trailer, rates=RATES)


def test_private_vehicle():
    assert (drive().basic, drive().fuel) == (D("31.30"), D("9.90"))
    assert drive(special=50).fuel == D("10.35")                       # 50×6×1.1 + 50×6×1.2
    assert drive(prices=("1.4", "1.6")).fuel == D("9.90")             # average of the receipts
    assert drive(km=1).fuel == D("0.10")                              # 0.099 rounded up
    assert drive(trailer=True).basic == D("36.00")                    # 0.35995 a km
    assert drive(kind="motorcycle").basic == D("9.00")
    assert drive(day="2025-12-31").basic == D("29.60")
    assert drive(norm="cycles", special=50).fuel == D("9.90")
    assert drive(norm="stn", special=100).fuel == D("12.60")
    assert drive(norm="ece", special=50, consumption_special="9").fuel == D("12.38")
    assert drive(norm="electric", fuel="electricity", consumption="18", special=100, prices=("0.3",)).fuel == D("6.48")
    assert drive(norm="agreed").fuel == D("9.00")


def test_started_kilometre_counts():
    assert rules.whole_km(D("100.1")) == 101


# ---------- trips ----------

@pytest.fixture
def firm(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    token = db.use(profiles.create("Firma", "firma").path)
    db.save_settings({"company_name": "Firma s.r.o.", "company_ico": "12345678"})
    yield
    db.release(token)


@pytest.fixture
def jana(firm):
    return travel.save_person(None, {"name": "Jana Vymyslená", "role": "director"})


@pytest.fixture
def peter(firm):
    return travel.save_person(None, {"name": "Peter Testovací", "role": "employee"})


@pytest.fixture
def car(jana):
    return travel.save_vehicle(None, {"person_id": str(jana), "name": "Auto", "plate": "ba000xx", "kind": "car", "fuel": "petrol",
                                      "norm": "single", "consumption": "6,0", "agreed_on": "2026-01-01"})


def form(*crew, **values):
    values = {"starts_at": "2026-12-10T08:00", "ends_at": "2026-12-10T16:00", "origin": "Bratislava", "destination": "Žilina",
              "purpose": "Rokovanie", "transport": "train"} | values
    return FormData([*values.items(), *(("crew", str(p)) for p in crew)])


def abroad(*stays, back, pocket="0", country=""):
    """stays: (country, time of entry, rate, currency, exchange rate), the last three are optional"""
    rows = [dict(zip(("country", "entered", "rate", "currency", "exchange"), (*s, *("45", "EUR", "")[len(s) - 2:]))) for s in stays]
    return FormData([("country", country or rows[-1]["country"]), ("abroad_to", back), ("pocket_percent", pocket),
                     *((f"stay_{k}", v) for r in rows for k, v in r.items())])


def join(*forms):
    return FormData([item for f in forms for item in f.multi_items()])


def by_car(car, *crew, **values):
    return form(*crew, **{"transport": "private_car", "vehicle_id": str(car), "km": "199,2", "fuel_prices": "1,50",
                          "fuel_source": "statistics"} | values)


def add(trip_id, data=b"", name="blocek.pdf", **values):
    travel.add_document(travel.load(trip_id), {"kind": "parking", "issued_on": "2026-12-10", "amount": "5,00", "person_id": ""} | values,
                        name if data else "", data)


def test_frequent_routes(jana, peter, car):
    def route(**values):
        return {"origin": "Bratislava", "destination": "Žilina", "priority": "2", "purpose": "", "vehicle_id": "", "km": "", "special_km": ""} | values
    travel.save_route(None, route(destination="Nitra", priority="3"))
    travel.save_route(None, route(destination="Zvolen"))
    first = travel.save_route(None, route(vehicle_id=str(car), km="400,4", purpose="Dodávka"))
    trip = travel.save(None, by_car(car, jana, peter))
    assert [(r["destination"], r["trips"]) for r in travel.routes()] == [("Žilina", 1), ("Zvolen", 0), ("Nitra", 0)]
    assert travel.routes()[0]["km"] == 401  # rounded up
    with pytest.raises(ValueError, match="viac ako všetkých"):
        travel.save_route(first, route(km="10", special_km="20"))

    client = FormClient(app, base_url="http://127.0.0.1")
    assert "Uložiť ako častú trasu" in client.get(f"/p/firma/cesty/{trip}").text
    assert "Trasa je medzi častými" in client.post(f"/p/firma/cesty/{trip}/trasa").text
    assert "Uložiť ako častú trasu" not in client.get(f"/p/firma/cesty/{trip}").text
    client.post(f"/p/firma/cesty/{trip}/trasa")
    assert len(travel.routes()) == 4 and {r["km"] for r in travel.routes()} == {0, 200, 401}
    assert client.get("/p/firma/cesty/nova").text.count("data-origin=") == 4
    assert client.get("/p/firma/cesty/udaje").text.count("Bratislava – Žilina") == 2
    assert "Trasa bola zmazaná" in client.post(f"/p/firma/cesty/trasy/{first}/zmazat").text and len(travel.routes()) == 3


def test_empty_amount_is_not_zero(jana):
    trip = travel.save(None, form(jana))
    with pytest.raises(ValueError, match="vyplň sumu"):
        add(trip, amount=" ")
    add(trip, kind="proof", amount="")
    assert [d["amount"] for d in travel.load(trip).documents] == ["0.00"]


def test_only_the_owner_gets_money_for_the_car(jana, peter, car):
    trip = travel.load(travel.save(None, by_car(car, jana, peter)))
    shares = {p["name"]: s for p, s in trip.shares}
    assert shares["Peter Testovací"].total == D("9.80")
    assert shares["Jana Vymyslená"].total == D("9.80") + D("62.60") + D("19.80")
    assert trip.warnings == []


def test_owner_has_to_be_in_the_crew(jana, peter, car):
    with pytest.raises(ValueError, match="Jana Vymyslená"):
        travel.save(None, by_car(car, peter))


def test_later_change_of_the_vehicle_does_not_change_the_trip(jana, car):
    trip = travel.save(None, by_car(car, jana))
    before = travel.load(trip).total
    travel.save_vehicle(car, {"person_id": str(jana), "name": "Auto", "plate": "BA000XX", "kind": "car", "fuel": "petrol",
                              "norm": "single", "consumption": "12"})
    assert travel.load(trip).total == before


def test_overlapping_trips_are_reported_on_both(jana, peter, car):
    first = travel.save(None, by_car(car, jana))
    second = travel.save(None, by_car(car, jana, peter, starts_at="2026-12-10T15:00", ends_at="2026-12-10T18:00", destination="Nitra"))
    travel.save(None, form(jana, starts_at="2026-12-10T18:00", ends_at="2026-12-10T20:00"))  # follows, no conflict
    assert [w[:45] for w in travel.load(first).warnings] == ["Jana Vymyslená má v tom istom čase inú cestu:", "Vozidlo BA000XX je v tom istom čase na inej c"]
    assert len(travel.load(second).warnings) == 2


def refuel(car, day="2026-12-09", price="1,40", data=b"%PDF-fuel"):
    travel.add_refuel({"vehicle_id": str(car), "refuel_on": day, "refuel_price": price, "refuel_quantity": "40"}, ("tank.pdf", data))
    return max(r["id"] for r in travel.refuels())


def with_refuels(trip_form, *ids):
    return FormData([*((k, v) for k, v in trip_form.multi_items() if k not in ("fuel_source", "fuel_prices")),
                     ("fuel_source", "receipt"), *(("refuels", str(i)) for i in ids)])


def test_one_refuel_for_more_trips(jana, car):
    first = refuel(car)
    trips = [travel.save(None, with_refuels(by_car(car, jana, starts_at=f"2026-12-{day}T08:00", ends_at=f"2026-12-{day}T16:00"), first))
             for day in (10, 11, 12)]
    for trip in map(travel.load, trips):
        assert trip.drive.fuel == D("18.48") and trip.warnings == []  # 200 km × 6 × 1.1 / 100 × 1.40
    assert [t["id"] for t in travel.refuels()[0]["trips"]] == trips
    with pytest.raises(ValueError, match="použité na cestách"):
        travel.delete_refuel(first)
    second = refuel(car, "2026-12-12", "1,60", b"%PDF-2")
    travel.save(trips[2], with_refuels(by_car(car, jana), first, second))
    assert travel.load(trips[2]).drive.price == D("1.5")
    travel.save(trips[2], by_car(car, jana))  # price of the statistics office
    travel.delete_refuel(second)


def test_new_refuel_is_saved_with_the_trip_only(jana, car):
    values = with_refuels(by_car(car, jana, refuel_on="2026-12-10", refuel_price="1,50", refuel_quantity="35"))
    with pytest.raises(ValueError, match="Účel"):
        travel.save(None, FormData([(k, v) for k, v in values.multi_items() if k != "purpose"]), ("t.pdf", b"%PDF-1"))
    assert travel.refuels() == []
    trip = travel.load(travel.save(None, values, ("t.pdf", b"%PDF-1")))
    assert [r["filename"] for r in trip.refuels] == ["t.pdf"] and trip.drive.fuel == D("19.80")
    with pytest.raises(ValueError, match="už uložený ako tankovanie z 10.12.2026"):
        travel.save(None, values, ("t.pdf", b"%PDF-1"))


def test_refuel_problems(jana, car):
    with pytest.raises(ValueError, match="Tankovanie: vyber"):
        travel.save(None, with_refuels(by_car(car, jana)))
    old = refuel(car, "2026-10-01", data=b"")
    warnings = travel.load(travel.save(None, with_refuels(by_car(car, jana), old))).warnings
    assert "nemá priložený doklad" in warnings[0] and "viac ako mesiac" in warnings[1]
    other = travel.save_vehicle(None, {"person_id": str(jana), "name": "Iné", "plate": "BA111XX", "kind": "car", "fuel": "petrol",
                                       "norm": "single", "consumption": "7"})
    with pytest.raises(ValueError, match="Tankovanie: vyber"):  # of another vehicle
        travel.save(None, with_refuels(by_car(other, jana), old))


def test_fuel_and_proof_are_not_refunded(jana, car):
    trip = travel.save(None, by_car(car, jana))
    before = travel.load(trip).total
    with pytest.raises(ValueError, match="Druh dokladu"):  # belongs to the vehicle
        add(trip, b"%PDF-1", kind="fuel", person_id=str(jana), amount="60")
    add(trip, b"%PDF-2", kind="proof", person_id=str(jana), amount="3")
    add(trip, b"%PDF-3", amount="7")  # paid by the company
    assert travel.load(trip).total == before and travel.load(trip).warnings == []
    add(trip, b"%PDF-4", person_id=str(jana))
    assert travel.load(trip).total == before + 5


def test_document_warnings(jana):
    first, second = travel.save(None, form(jana)), travel.save(None, form(jana, starts_at="2026-12-11T08:00", ends_at="2026-12-11T10:00"))
    add(first, b"%PDF-1")
    add(second, b"%PDF-1")
    add(second, issued_on="2026-12-11", person_id=str(jana))
    warnings = " ".join(travel.load(second).warnings)
    assert "aj pri inej ceste: Žilina" in warnings
    assert "nie je z času cesty" in warnings and "nemá priložený súbor" in warnings


def test_photo_is_made_smaller_and_other_files_are_refused(jana):
    trip = travel.save(None, form(jana))
    out = io.BytesIO()
    Image.new("RGB", (4000, 3000), "white").save(out, "PNG")
    add(trip, out.getvalue(), "foto.png")
    [document] = travel.load(trip).documents
    stored = travel.document_file(trip, document["id"])
    assert stored["filename"] == "foto.jpg" and Image.open(io.BytesIO(stored["data"])).size == (2000, 1500)
    with pytest.raises(ValueError, match="PDF, JPG"):
        add(trip, b"<svg onload='x'>", "x.jpg")


def test_payer_cannot_leave_the_crew(jana, peter):
    trip = travel.save(None, form(jana, peter))
    add(trip, person_id=str(peter))
    with pytest.raises(ValueError, match="Peter Testovací"):
        travel.save(trip, form(jana))


def test_editing_keeps_meals_of_remaining_days_only(jana):
    trip = travel.save(None, form(jana, ends_at="2026-12-11T16:00"))
    travel.save_free_meals(travel.load(trip), {f"meal_{jana}_2026-12-10_lunch": "1", f"meal_{jana}_2026-12-11_lunch": "1"})
    travel.save(trip, form(jana))
    assert travel.load(trip).free_meals == {jana: {date(2026, 12, 10): {"lunch"}}}


def test_closed_month(jana):
    trip = travel.save(None, form(jana, starts_at="2026-11-30T08:00", ends_at="2026-11-30T16:00"))
    december = travel.save(None, form(jana))
    travel.close("2026-11")
    loaded = travel.load(trip)
    for change in (lambda: travel.save(trip, form(jana)), lambda: travel.delete(loaded), lambda: add(trip),
                   lambda: travel.save_free_meals(loaded, {}),
                   lambda: travel.save(december, form(jana, starts_at="2026-11-30T08:00", ends_at="2026-11-30T16:00")),
                   lambda: travel.add_rates({"valid_from": "2026-11-01"})):
        with pytest.raises(ValueError, match="november 2026"):
            change()
    travel.reopen("2026-11")
    travel.delete(loaded)
    assert travel.in_month("2026-11") == []


def test_current_month_cannot_be_closed(firm):
    with pytest.raises(ValueError, match="neskončil"):
        travel.close(date.today().isoformat()[:7])


def test_own_rates(jana):
    new = {"meals_5": "10", "meals_12": "15", "meals_18": "22", "car": "0,33", "motorcycle": "0,1", "source": "1/2027 Z. z."}
    travel.add_rates(new | {"valid_from": "2026-12-05"})
    trip = travel.load(travel.save(None, form(jana)))
    assert trip.total == 10
    travel.add_rates(new | {"valid_from": "2025-01-01"})
    travel.save(None, form(jana, starts_at="2025-02-01T08:00", ends_at="2025-02-01T16:00"))
    oldest = travel.rates()[0]
    with pytest.raises(ValueError, match="nedali vypočítať"):
        travel.delete_rates(oldest.id)


def test_trip_belongs_to_the_month_of_its_end(jana, peter):
    travel.save(None, form(jana, starts_at="2026-11-30T20:00", ends_at="2026-12-01T10:00"))
    travel.save(None, form(peter))
    assert travel.in_month("2026-11") == []
    assert [(s.person["name"], s.total) for s in travel.statements("2026-12")] == [
        ("Jana Vymyslená", D("9.80")), ("Peter Testovací", D("9.80"))]


@pytest.mark.parametrize("changes, error", [
    ({"ends_at": "2026-12-10T08:00"}, "po jej začiatku"), ({"starts_at": "2025-11-30T08:00", "ends_at": "2025-11-30T09:00"}, "Sadzby"),
    ({"ends_at": "0226-12-10T16:00"}, "Koniec cesty: skontroluj rok"),
])
def test_invalid_trips(jana, changes, error):
    with pytest.raises(ValueError, match=error):
        travel.save(None, form(jana, **changes))


# ---------- statement and backup ----------

def full_statement(jana, peter, car):
    trip = travel.save(None, join(by_car(car, jana, peter), abroad(("Rakúsko", "2026-12-10T09:00"), back="2026-12-10T15:00", pocket="10")))
    travel.save_free_meals(travel.load(trip), {f"meal_{jana}_2026-12-10_lunch": "1"})
    add(trip, b"%PDF-1", person_id=str(jana), note="garáž")
    return next(s for s in travel.statements("2026-12") if s.person["id"] == jana)


def test_statement_pdf(jana, peter, car, tmp_path):
    statement = full_statement(jana, peter, car)
    data = pdf.build_travel(statement, db.supplier_snapshot(db.get_settings()))
    text = " ".join("".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages).split())
    for expected in ("Jana Vymyslená", "december 2026", "200 km × 0,313 €/km", "znížené o jedlo zadarmo: obed", "Parkovanie, mýto, garáž"):
        assert expected in text
    assert statement.total == statement.meals + statement.pocket + statement.rounding + D("62.60") + D("19.80") + 5
    if verapdf := shutil.which("verapdf"):
        (tmp_path / "vykaz.pdf").write_bytes(data)
        run = subprocess.run([verapdf, "-f", "ua1", "--format", "text", str(tmp_path / "vykaz.pdf")], capture_output=True, text=True, timeout=120)
        assert run.stdout.startswith("PASS"), run.stdout + run.stderr


def test_backup_leaves_out_the_oldest_files_above_the_limit(jana, monkeypatch):
    trip = travel.save(None, form(jana))
    add(trip, b"%PDF-" + b"1" * 1000)
    add(trip, b"%PDF-" + b"2" * 1000)
    sent = {}
    monkeypatch.setattr(backups, "MAX_TRAVEL_FILES", 1500)
    monkeypatch.setattr(mailer, "setup_error", lambda *a: "")
    monkeypatch.setattr(mailer, "send", lambda **k: sent.update(k))
    backups.send_now(db.current_path(), date(2026, 12, 30))
    assert "Doklady k cestám bez súboru: 1" in sent["body"]
    assert all(d["size"] for d in travel.load(trip).documents)  # only the copy was changed


# ---------- pages ----------

def test_pages(firm):
    with FormClient(app, follow_redirects=True) as client:
        base = "/p/firma/cesty"
        assert "pridáš ľudí" in client.get(base).text
        assert "Najprv pridaj" in client.get(f"{base}/nova").text
        client.post(f"{base}/ludia", data={"name": "Jana Vymyslená", "role": "director"})
        client.post(f"{base}/vozidla", data={"person_id": "1", "name": "Auto", "plate": "BA000XX", "kind": "car", "fuel": "diesel",
                                             "norm": "cycles", "consumption": "5"})
        assert "BA000XX" in client.get(f"{base}/udaje").text
        values = {k: v for k, v in by_car(1, 1).items() if k != "crew"} | {"crew": ["1"]}
        wrong = client.post(f"{base}/nova", data=values | {"km": "x"})
        assert "Kilometre: zadaj platné číslo" in wrong.text and 'value="Žilina"' in wrong.text
        page = client.post(f"{base}/nova", data=values)
        assert "Cesta bola uložená" in page.text and "nemá pred cestou písomnú dohodu" in page.text
        page = client.post(f"{base}/1/doklady", data={"kind": "parking", "issued_on": "2026-12-10", "amount": "4", "person_id": "1"},
                           files={"file": ("p.pdf", b"%PDF-1", "application/pdf")})
        assert "Doklad bol pridaný" in page.text
        file = client.get(f"{base}/1/doklady/1")
        assert file.content == b"%PDF-1" and file.headers["x-content-type-options"] == "nosniff"
        assert re.search(r"checked\s*>\s*obed", client.post(f"{base}/1/strava", data={"meal_1_2026-12-10_lunch": "1"}).text)
        assert "Žilina" in client.get(f"{base}?mesiac=2026-12").text
        assert client.get(f"{base}/vykaz/2026-12/1").content.startswith(b"%PDF")
        assert "Tankovanie bolo pridané" in client.post(f"{base}/tankovania", data={
            "vehicle_id": "1", "refuel_on": "2026-12-09", "refuel_price": "1,4", "refuel_quantity": "30"},
            files={"refuel_file": ("t.pdf", b"%PDF-t", "application/pdf")}).text
        assert client.get(f"{base}/tankovania/1").content == b"%PDF-t"
        page = client.post(f"{base}/1/upravit", data=values | {"fuel_source": "receipt", "refuels": ["1"]})
        assert "Tankovanie 09.12.2026" in page.text
        for path in ("1/upravit", "nova?kopia=1", "nova?mesiac=2026-11"):
            assert client.get(f"{base}/{path}").status_code == 200
        assert client.get(f"{base}?mesiac=2026-13").status_code == 404
        assert "môžeš ju iba archivovať" in client.post(f"{base}/ludia/1/zmazat").text
        assert "Cesta bola zmazaná" in client.post(f"{base}/1/zmazat").text


def test_yearly_overview(jana, peter):
    travel.save(None, form(jana, starts_at="2026-03-10T08:00", ends_at="2026-03-10T16:00"))
    travel.save(None, form(jana, peter, starts_at="2026-03-10T09:00", ends_at="2026-03-10T17:00"))
    travel.save(None, form(peter, starts_at="2025-12-10T08:00", ends_at="2025-12-10T16:00", destination="Nitra"))
    travel.close("2026-03")
    with FormClient(app) as client:
        def months(query):
            page = html.fromstring(client.get(f"/p/firma/cesty{query}").text)
            return page.xpath("//select[@name='year']/option[@selected]/@value"), {
                m.get("id")[2:]: (" ".join(m.find("summary").text_content().split()), m.get("open") is not None)
                for m in page.xpath("//details[contains(@class, 'month')]")}
        year, found = months("?mesiac=2026-03")
        assert year == ["2026"] and list(found) == [f"2026-{n:02}" for n in range(1, 13)]
        assert found["2026-03"] == ("marec 2 cesty Jana Vymyslená, Peter Testovací Skontroluj: 2 Uzavretý 27,90 €", True)
        assert found["2026-04"] == ("apríl bez ciest", False)
        year, found = months("?year=2025")
        assert year == ["2025"] and found["2025-12"][0].startswith("december 1 cesta Peter")
        assert months("?year=1999")[0] == [date.today().isoformat()[:4]]


def test_route_remembers_the_usual_times(jana):
    with pytest.raises(ValueError, match="Návrat: zadaj čas"):
        travel.save_route(None, {"origin": "Nitra", "destination": "Brno", "priority": "2", "returns_at": "25:00"})
    with pytest.raises(ValueError, match="vyber krajinu cieľa"):
        travel.save_route(None, {"origin": "Nitra", "destination": "Brno", "priority": "2", "border_out": "07:00"})
    travel.save_route(None, {"origin": "Nitra", "destination": "Trnava", "priority": "2", "leaves_at": "06:30"})
    assert [(r["leaves_at"], r["returns_at"]) for r in travel.routes()] == [("06:30", "")]
    travel.add_route(travel.load(travel.save(None, form(jana))))
    assert all(len(r["leaves_at"]) == 5 for r in travel.routes())
