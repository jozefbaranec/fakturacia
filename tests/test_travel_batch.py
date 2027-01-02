"""New trips described in a text: one fills in the form, more of them are confirmed in a list."""

from datetime import date
from urllib.parse import urlencode

import pytest
from lxml import html

from app import ai, fuel_prices, main, travel, travel_batch, travel_prompt
from tests.test_travel_plans import FUEL, client, form, jana, refuel, upload, vehicle  # noqa: F401

NEW, MORE = "/p/firma/cesty/nova", "/p/firma/cesty/nova/viac"
TRIP = {k: [] if k == "crew" else None for k in travel_prompt._TRIP}


class TripsAI:
    provider = ai.PROVIDERS["claude"]

    def __init__(self, *trips, error="", **more):
        self.error, self.asked = error, []
        self.answer = {"trips": [TRIP | t for t in trips], "regular": False, "fuel_price": "default", "question": None, "not_covered": []} | more

    def ask(self, instructions, mime, data, schema):
        self.asked.append(instructions)
        if self.error:
            raise ai.AIError(self.error)
        return self.answer


@pytest.fixture
def prices(monkeypatch):
    """Until the sixth of December, later only the refuellings are known."""
    week = fuel_prices.Week(date(2026, 11, 30), date(2026, 12, 6), {"CP_07202102": "1.555", "CP_07202105": "1.444"})
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [week])


@pytest.fixture
def send(client, monkeypatch):  # noqa: F811
    def post(service, text="Text", **data):
        monkeypatch.setattr(main, "_ai", lambda: service)
        return client.post(NEW, data={"akcia": "zadanie", "prompt": text} | data).text
    return post


def sent(page):
    """What the browser sends from the filled in form."""
    [found] = html.fromstring(page).xpath("//form[@data-current]")
    for part in found.xpath(".//fieldset[@disabled]"):
        part.drop_tree()
    values = {}
    for key, value in found.form_values():
        values.setdefault(key, []).append(value)
    return values


def trip(day, destination="Nitra", **values):
    return {"starts_on": f"2026-12-{day}", "ends_on": f"2026-12-{day}", "origin": "Stupava", "destination": destination, "purpose": "Servis",
            "transport": "train", "leaves_at": "07:00", "returns_at": "15:00"} | values


def test_one_trip_fills_the_form(client, jana, vehicle, prices, send):  # noqa: F811
    refuel(vehicle, "2026-12-05", "1.50")
    drive = {"transport": "private_car", "vehicle": str(vehicle), "km": "210"}
    page = send(TripsAI(trip("10", ends_on="2026-12-12", **drive, returns_at=None), not_covered=["Cez Brno"]), "Cesta do Nitry")
    values = sent(page)
    assert (values["starts_at"], values["ends_at"]) == (["2026-12-10T07:00"], ["2026-12-12T16:00"])
    assert values["fuel_source"] == ["receipt"] and len(values["refuels"]) == 1  # the office has no price
    assert "skontroluj: čas návratu" in page and "Cez Brno" in page and "data-refused" in page and travel.in_month("2026-12") == []
    client.post(NEW, data=values)
    [saved] = travel.in_month("2026-12")
    assert (saved.km, saved.fuel_prices, saved.ends_at) == (210, "1.50", "2026-12-12T16:00")
    assert sent(send(TripsAI(trip("03", **drive))))["fuel_source"] == ["statistics"]


def test_waiting_refuelling_is_chosen(client, jana, vehicle, prices, send):  # noqa: F811
    upload(jana, FUEL | {"issued_on": "2026-12-07"})
    values = sent(send(TripsAI(trip("10", transport="private_car", vehicle=str(vehicle), km="210"))))
    assert values["fuel_source"] == ["receipt"] and len(values["receipts"]) == 1
    client.post(NEW, data=values)
    assert travel.in_month("2026-12")[0].fuel_prices == "1.40"


def test_further_text_keeps_the_rest_of_the_form(client, jana, vehicle, prices, send):  # noqa: F811
    item = trip("03", transport="private_car", vehicle=str(vehicle), km="210")
    values = sent(send(TripsAI(item))) | {"fuel_prices": ["1,7"], "note": ["Moja"], "purpose": ["Porada"]}
    service = TripsAI(item | {"id": "1", "purpose": "Porada", "returns_at": "18:00"})
    changed = sent(send(service, "Návrat o 18:00", earlier="Text", current=urlencode(values, doseq=True)))
    assert '"purpose": "Porada"' in service.asked[0] and '"id": "1"' in service.asked[0]
    assert {k for k in changed if changed[k] != values.get(k)} - {"_csrf"} == {"ends_at", "earlier"} and changed["ends_at"] == ["2026-12-03T18:00"]
    assert (changed["fuel_prices"], changed["note"], changed["purpose"]) == (["1,7"], ["Moja"], ["Porada"])
    page = send(TripsAI(error="Služba neodpovedá."), "Ešte niečo", earlier="Text", current=urlencode(changed, doseq=True))
    assert "Služba neodpovedá." in page and "Ešte niečo</textarea>" in page and sent(page)["note"] == ["Moja"]


def test_more_trips_are_confirmed_in_a_list(client, jana, vehicle, prices, send):  # noqa: F811
    refuel(vehicle, "2026-12-05", "1.50")
    travel.save(None, form(jana, starts_at="2026-12-16T17:00", ends_at="2026-12-16T20:00", destination="Martin"))
    drive = {"transport": "private_car", "vehicle": str(vehicle), "km": "210"}
    page = send(TripsAI(trip("03", **drive), trip("10", "Žilina", **drive | {"km": "400"}), trip("16"), trip("17", purpose=None), trip("19")))
    values = sent(page)
    assert values["chosen"] == ["1", "2", "5"] and values["price_1"] == ["1,555"] and values["price_2"] == ["1,50"]  # a Saturday was named by the user
    assert "V ten deň už je cesta Martin" in page and "Účel" in page and "sobota" in page and len(travel.in_month("2026-12")) == 1

    values |= {"chosen": ["1", "2", "4"], "purpose_4": ["Porada"]}
    done = client.post(MORE, data=values).text
    assert "Vytvorené cesty: 3" in done
    assert [(t.destination, t.km, t.fuel_source, t.row["purpose"]) for t in travel.in_month("2026-12")] == [
        ("Nitra", 210, "statistics", "Servis"), ("Žilina", 400, "receipt", "Servis"), ("Martin", 0, "", "Servis"), ("Nitra", 0, "", "Porada")]


def test_nothing_is_saved_when_one_is_wrong(client, jana, prices, send):  # noqa: F811
    values = sent(send(TripsAI(trip("03"), trip("03", "Trnava"))))
    assert values["chosen"] == ["1"]
    page = client.post(MORE, data=values | {"chosen": ["1", "2"]}).text
    assert "V tom čase už je cesta Nitra" in page and travel.in_month("2026-12") == [] and sent(page)["chosen"] == ["1", "2"]
    assert "Vyber aspoň jednu cestu" in client.post(MORE, data={k: v for k, v in values.items() if k != "chosen"}).text


def test_price_of_another_day_is_not_used(client, jana, vehicle, prices, send):  # noqa: F811
    refuel(vehicle, "2026-12-05", "1.50")
    drive = {"transport": "private_car", "vehicle": str(vehicle), "km": "210"}
    values = sent(send(TripsAI(trip("03", **drive), trip("04", **drive)))) | {"first_1": ["2026-12-10"], "price_2": ["1,7"]}
    page = client.post(MORE, data=values).text
    assert "zmenil sa deň alebo vozidlo" in page and travel.in_month("2026-12") == []
    again = sent(page)
    assert again["price_1"] == ["1,50"] and again["price_2"] == ["1,7"]
    assert "Vytvorené cesty: 2" in client.post(MORE, data=again).text
    assert [t.fuel_source for t in travel.in_month("2026-12")] == ["statistics", "receipt"]


def test_further_text_changes_the_list(client, jana, vehicle, prices, send):  # noqa: F811
    drive = {"transport": "private_car", "vehicle": str(vehicle), "km": "210"}
    values = sent(send(TripsAI(trip("01", **drive), trip("02"), trip("03")))) | {"price_1": ["1,7"], "chosen": ["1", "3"], "km_1": ["220"]}
    service = TripsAI(trip("01", id="1", **drive | {"km": "220"}), trip("02", id="2"), trip("04"))
    changed = sent(send(service, "Namiesto tretieho štvrtého", earlier="Text", current=urlencode(values, doseq=True)))
    assert changed["trip"] == ["1", "2", "3"] and changed["first_3"] == ["2026-12-04"] and changed["chosen"] == ["1", "3"]  # the second stays unmarked
    assert changed["price_1"] == ["1,7"] and changed["km_1"] == ["220"]
    failed = send(TripsAI(error="Služba neodpovedá."), "Ešte", earlier="Text", current=urlencode(changed, doseq=True))
    assert "Služba neodpovedá." in failed and sent(failed)["trip"] == ["1", "2", "3"]
    one = sent(send(TripsAI(trip("01", id="1", **drive | {"km": "220"})), "Iba prvú", earlier="Text", current=urlencode(changed, doseq=True)))
    assert one["km"] == ["220"] and one["starts_at"] == ["2026-12-01T07:00"]


def test_trips_abroad(client, jana, prices, send):  # noqa: F811
    values = sent(send(TripsAI(trip("01", "Viedeň"), trip("02", "Viedeň"))))
    assert values["country_1"] == ["Rakúsko"] and "chosen" not in values  # the border has to be filled in
    values |= {"border_out_1": ["08:00"], "border_back_1": ["14:00"]}
    checked = sent(client.post(MORE, data=values | {"akcia": "skontrolovat"}).text)
    assert checked["chosen"] == ["1"]
    assert "Vytvorené cesty: 1" in client.post(MORE, data=checked).text
    assert travel.in_month("2026-12")[0].stays[0]["eur"] == 45
    page = send(TripsAI(trip("03", "Viedeň")))
    assert 'name="abroad_to"' in page and '<option value="Rakúsko" data-rate="45" data-currency="EUR" selected>' in page


def test_regular_trips_open_the_other_page(client, jana, monkeypatch, send):  # noqa: F811
    from tests.test_travel_prompt import EMPTY
    service = TripsAI(regular=True)
    ask = service.ask
    service.ask = lambda text, mime, data, schema: ask(text, mime, data, schema) if schema is travel_prompt.TRIPS_SCHEMA else EMPTY | {
        "origin": "Stupava", "destination": "Nitra", "weekdays": [1], "first": "2026-12-01", "last": "2026-12-31", "purpose": "Servis", "transport": "train"}
    page = send(service, "Každý utorok Nitra")
    assert "<h1>Pravidelné cesty</h1>" in page and 'value="2026-12-01" checked' in page


def test_problems(client, jana, send):  # noqa: F811
    assert "vlastnú AI" in client.get(NEW).text
    assert "AI nie je pripojená" in send(None, "Nitra")
    page = send(TripsAI(question="Ktoré auto myslíš?"))
    assert "Ktoré auto myslíš?" in page and 'name="starts_at"' in page
    assert "nie je žiadna cesta" in send(TripsAI(trips="x")) and "najviac 40" in send(TripsAI(*[trip("01")] * 41))
    page = send(TripsAI({"id": "7", "starts_on": "zajtra", "crew": ["99"], "vehicle": "99", "destination": "<b>Nitra</b>"}))
    assert "&lt;b&gt;Nitra" in page and "deň cesty" in page and sent(page)["starts_at"] == [f"{date.today()}T08:00"]
    saved = travel.save(None, form(jana, starts_at="2026-12-08T12:00", ends_at="2026-12-08T20:00"))
    assert "data-prompt" not in client.get(f"/p/firma/cesty/{saved}/upravit").text
    assert travel_batch.trips(form(jana)) == []
