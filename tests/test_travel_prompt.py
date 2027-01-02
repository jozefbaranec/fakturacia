from datetime import date
from urllib.parse import urlencode

import pytest
from lxml import html
from starlette.datastructures import FormData

from app import ai, fuel_prices, main, travel, travel_plans, travel_prompt
from tests.test_travel_plans import URL, client, form, jana, refuel, vehicle  # noqa: F401

PROMPT = ("Použiť pravidelnú pracovnú cestu Stupava - Nitra každý utorok a štvrtok od septembra 2026 do konca roka. Súkromné auto Seat Alhambra. "
          "Ak je v tom období aj iná cesta, vynechaj tento deň.")
EMPTY = {k: [] if v.get("type") == "array" else None for k, v in travel_prompt._PROPERTIES.items()} | {"fuel_price": "default"}
DEFAULTS = {"first": "2026-12-01", "last": "2026-12-31", "leaves_at": "08:00", "returns_at": "16:00", "origin": "Trnava", "holidays": ["sk"], "crew": []}


class TextAI:
    provider = ai.PROVIDERS["claude"]

    def __init__(self, error="", **answer):
        self.error, self.answer, self.asked = error, EMPTY | answer, []

    def ask(self, instructions, mime, data, schema):
        assert (mime, data) == ("", b"")
        self.asked.append(instructions)
        if self.error:
            raise ai.AIError(self.error)
        return self.answer


@pytest.fixture
def alhambra(jana):  # noqa: F811
    return travel.save_vehicle(None, {"name": "Seat Alhambra", "plate": "BA444XX", "person_id": str(jana), "kind": "car", "fuel": "diesel",
                                      "norm": "single", "consumption": "7", "agreed_on": "2026-01-01"})


@pytest.fixture
def route(vehicle):  # noqa: F811
    """Saved with another vehicle."""
    return travel.save_route(None, {"origin": "Stupava", "destination": "Nitra", "priority": "2", "purpose": "Servis", "km": "210",
                                    "vehicle_id": str(vehicle), "leaves_at": "07:00", "returns_at": "15:00"})


def asked_for(route, alhambra, **values):  # noqa: F811
    return TextAI(**{"route": str(route), "origin": "Stupava", "destination": "Nitra", "weekdays": [1, 3], "first": "2026-09-01", "last": "2026-12-31",
                     "transport": "private_car", "vehicle": str(alhambra), "holidays": ["sk"]} | values)


def read(service, text="Cesty", **defaults):
    return travel_prompt.read(service, text, DEFAULTS | defaults, date(2027, 1, 2))


def test_settings_from_the_text_and_the_route(jana, route, alhambra):  # noqa: F811
    service = asked_for(route, alhambra)
    plan = read(service, PROMPT)
    wanted = {"first": "2026-09-01", "last": "2026-12-31", "weekdays": ["1", "3"], "origin": "Stupava", "destination": "Nitra", "purpose": "Servis", "km": "210",
              "leaves_at": "07:00", "returns_at": "15:00", "transport": "private_car", "vehicle_id": str(alhambra), "crew": [str(jana)]}
    assert {k: plan.values[k] for k in wanted} == wanted and plan.notes == [] and plan.source == travel_plans.AUTO
    [sent] = service.asked
    assert "2027-01-02" in sent and PROMPT in sent and "Seat Alhambra" in sent and "BA444XX" not in sent


def test_last_used_settings_are_preferred(jana, route, alhambra):  # noqa: F811
    travel_plans.create(form(jana, days=("2026-12-01",), purpose="Školenie", leaves_at="06:15", km="210", route_1=str(route), **{"price_2026-12-01": "1,5"}))
    values = read(asked_for(route, alhambra)).values
    assert (values["purpose"], values["leaves_at"], values["km"], values["route_1"]) == ("Školenie", "06:15", "210", "")
    assert read(asked_for(route, alhambra, purpose="Porada", leaves_at="9:99")).values["purpose"] == "Porada"


def test_what_is_missing_or_not_possible_is_told(jana, vehicle):  # noqa: F811
    plan = read(TextAI(destination="nitra", weekdays=[1], transport="private_car", not_covered=["Každý druhý týždeň"]))
    assert "začiatok obdobia, koniec obdobia, čas odchodu, čas návratu" in plan.notes[0] and "Každý druhý týždeň" in plan.notes[1]
    assert plan.values["vehicle_id"] == str(vehicle) and plan.values["km"] == ""  # the only one, but the distance is not guessed


def test_wrong_answer_is_ignored(jana):  # noqa: F811
    plan = read(TextAI(route="99", vehicle="99", crew=["99"], weekdays=[9, "x"], first="tomorrow", leaves_at=5, transport="rocket", km="-3",
                       holidays=["xx"], fuel_price="free", not_covered="x"))
    assert (plan.values["weekdays"], plan.values["crew"], plan.values["transport"], plan.values["first"], plan.values["km"]) == ([], [], "", "2026-12-01", "")
    assert read(TextAI(**{k: None for k in EMPTY})).values["weekdays"] == []


@pytest.mark.parametrize("text, error", [(" ", "Napíš"), ("x" * 1001, "najviac")])
def test_wrong_text(jana, text, error):  # noqa: F811
    with pytest.raises(ValueError, match=error):
        read(TextAI(), text)


def submitted(page):
    """What the browser sends from the form with the days."""
    [found] = html.fromstring(page).xpath("//form[@data-plan]")
    for part in found.xpath(".//fieldset[@disabled]"):  # lxml would send it
        part.drop_tree()
    values = {}
    for key, value in found.form_values():
        values.setdefault(key, []).append(value)
    return values


def test_from_the_text_to_the_trips(client, jana, route, alhambra, monkeypatch):  # noqa: F811
    week = fuel_prices.Week(date(2026, 8, 31), date(2026, 12, 20), {"CP_07202105": "1.555"})
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [week] if year == 2026 else [])
    refuel(alhambra, "2026-12-16", "1.60")
    travel.save(None, form(jana, starts_at="2026-10-06T17:00", ends_at="2026-10-06T20:00", destination="Martin"))
    monkeypatch.setattr(main, "_ai", lambda: asked_for(route, alhambra))
    page = client.post(URL, data={"akcia": "zadanie", "prompt": PROMPT}).text
    assert PROMPT in page and "V ten deň už je cesta Martin" in page and len(travel.in_month("2026-10")) == 1
    values = submitted(page)
    assert "2026-10-06" not in values["days"] and "2026-12-24" not in values["days"] and len(values["days"]) == 34
    assert "Vytvorené cesty: 34" in client.post(URL, data=values | {"akcia": "vytvorit"}).text
    trips = travel.in_month("2026-12")
    assert [(t.starts_at[8:10], t.fuel_source, t.fuel_prices) for t in trips][-3:] == [
        ("22", "receipt", "1.60"), ("29", "receipt", "1.60"), ("31", "receipt", "1.60")]
    assert trips[0].fuel_source == "statistics" and {t.vehicle_id for t in trips} == {alhambra}


def test_trip_abroad_can_be_created(client, jana, monkeypatch):  # noqa: F811
    travel.save_route(None, {"origin": "Stupava", "destination": "Viedeň", "priority": "2", "purpose": "Porada", "leaves_at": "07:00", "returns_at": "15:00",
                             "country": "Rakúsko", "border_out": "08:00", "border_back": "14:00"})
    monkeypatch.setattr(main, "_ai", lambda: TextAI(destination="Viedeň", weekdays=[0], transport="train", first="2026-12-07", last="2026-12-07"))
    values = submitted(client.post(URL, data={"akcia": "zadanie", "prompt": "x"}).text)
    assert "Vytvorené cesty: 1" in client.post(URL, data=values | {"akcia": "vytvorit"}).text
    assert travel.in_month("2026-12")[0].stays[0]["eur"] == 45


def current(jana, days=(), **values):  # noqa: F811
    """The form on the screen, with all its regular days."""
    base = form(jana, days=days, **values)
    shown = {f"purpose_{d.id}": "Servis" for d in travel_plans.propose(base, travel_plans.NO_PRICES) if not d.skipped}
    return FormData([*base.multi_items(), *shown.items(), ("shown", "x")])


def further(service, now):
    return travel_prompt.read(service, "Zmeň to", DEFAULTS, date(2027, 1, 2), now, ["Cesty do Nitry"], "Ktoré auto?")


def test_further_text_changes_only_what_it_says(jana, vehicle, route):  # noqa: F811
    now = current(jana, days=("2026-12-01", "2026-12-08"), last="2026-12-11", transport="private_car", vehicle_id=str(vehicle), km="190", special_km="20", note="x")
    service = TextAI(origin="Stupava", destination="Nitra", weekdays=[1, 3], km="190", leaves_at="06:30", left_out=[{"first": "2026-12-03", "last": "2026-12-03"}])
    plan = further(service, now)
    before = travel_plans.settings(now) | {"first": "2026-12-01", "last": "2026-12-11"}
    assert plan.values == before | {"leaves_at": "06:30", "holidays": []} and plan.notes == [] and plan.left_out == ["2026-12-03/2026-12-03"]
    [sent] = service.asked
    assert "Cesty do Nitry" in sent and "Ktoré auto?" in sent and '"2026-12-03"' in sent and '"2026-12-10"' in sent and '"2026-12-08"' not in sent
    assert further(TextAI(), now).values["weekdays"] == ["1", "3"]


def test_further_text_with_another_town(jana, alhambra, route):  # noqa: F811
    travel.save_route(None, {"origin": "Stupava", "destination": "Brno", "priority": "2", "purpose": "Porada", "km": "280", "country": "Česko",
                             "vehicle_id": str(travel.vehicles()[0]["id"]), "border_out": "08:00", "border_back": "14:00"})
    now = current(jana, transport="private_car", vehicle_id=str(alhambra), km="210")
    repeated = {"weekdays": [1, 3], "km": "210", "purpose": "Servis", "vehicle": str(alhambra), "transport": "private_car"}
    values = further(TextAI(destination="Brno", **repeated), now).values
    assert (values["km"], values["country"], values["purpose"], values["vehicle_id"], values["abroad_rate"]) == ("280", "Česko", "Porada", str(alhambra), "600")
    values = further(TextAI(destination="Martin", **repeated), now).values
    assert (values["destination"], values["km"], values["vehicle_id"]) == ("Martin", "", str(alhambra))  # not the distance to Nitra


def test_conversation_on_the_page(client, jana, monkeypatch):  # noqa: F811
    base = {"origin": "Stupava", "destination": "Nitra", "weekdays": [1, 3], "purpose": "Servis", "transport": "train", "first": "2026-12-01", "last": "2026-12-20"}

    def send(service, **data):
        monkeypatch.setattr(main, "_ai", lambda: service)
        return client.post(URL, data={"akcia": "zadanie", "prompt": "Text"} | data).text
    out = [{"first": "2026-12-07", "last": "2026-12-11"}]
    page = send(TextAI(**base, left_out=out, question="Myslíš vlak?", not_covered=["Každý druhý týždeň"]))
    values = submitted(page)
    assert values["days"] == ["2026-12-01", "2026-12-03", "2026-12-15", "2026-12-17"] and "Myslíš vlak?" in page and "Čo zmeniť alebo doplniť?" in page
    again = submitted(client.post(URL, data=values | {"akcia": "dni", "leaves_at": "06:00"}).text)  # the days are made again
    assert again["days"] == values["days"] and again["earlier"] == ["Text"] and len(again["notes"]) == 2

    values |= {"days": ["2026-12-01", "2026-12-15", "2026-12-17"], "purpose_2026-12-01": "Školenie"}  # by hand
    now = urlencode(values, doseq=True)
    service = TextAI(**base, left_out=[*out, {"first": "2026-12-03", "last": "2026-12-03"}], returns_at="18:00")
    page = send(service, current=now, earlier="Text", prompt="Návrat o 18:00")
    values = submitted(page)
    assert values["days"] == ["2026-12-01", "2026-12-15", "2026-12-17"] and values["purpose_2026-12-01"] == ["Školenie"]
    assert values["returns_at"] == ["18:00"] and values["earlier"] == ["Text", "Návrat o 18:00"] and "Myslíš vlak?" not in page
    failed = send(TextAI(error="Služba neodpovedá."), current=urlencode(values, doseq=True), earlier="Text", prompt="Ešte niečo")
    assert "Služba neodpovedá." in failed and "Ešte niečo</textarea>" in failed and submitted(failed)["days"] == values["days"]
    assert "Vytvorené cesty: 3" in client.post(URL, data=values | {"akcia": "vytvorit"}).text
    assert [t.row["purpose"] for t in travel.in_month("2026-12")] == ["Školenie", "Servis", "Servis"]


def test_own_price_stays_only_with_the_same_vehicle(client, jana, vehicle, alhambra, monkeypatch):  # noqa: F811
    week = fuel_prices.Week(date(2026, 11, 30), date(2026, 12, 31), {"CP_07202105": "1.555", "CP_07202102": "1.655"})
    monkeypatch.setattr(fuel_prices, "weeks", lambda year: [week])
    now = current(jana, days=("2026-12-01",), last="2026-12-01", transport="private_car", vehicle_id=str(vehicle), km="210")
    now = urlencode([*now.multi_items(), ("price_2026-12-01", "1,7")])
    for chosen, price in ((vehicle, "1,7"), (alhambra, "1,555")):
        monkeypatch.setattr(main, "_ai", lambda chosen=chosen: TextAI(vehicle=str(chosen)))
        page = client.post(URL, data={"akcia": "zadanie", "prompt": "x", "earlier": "y", "current": now}).text
        assert submitted(page)["price_2026-12-01"] == [price]


def test_page_after_problems(client, jana, monkeypatch):  # noqa: F811
    assert "data-prompt" not in client.get(URL).text and "vlastnú AI" in client.get(URL).text
    assert "AI nie je pripojená" in client.post(URL, data={"akcia": "zadanie", "prompt": "Nitra"}).text
    monkeypatch.setattr(main, "_ai", lambda: TextAI(error="Služba neodpovedá."))
    page = client.post(URL, data={"akcia": "zadanie", "prompt": "Cesty do Nitry"}).text
    assert "Služba neodpovedá." in page and "Cesty do Nitry</textarea>" in page
    monkeypatch.setattr(main, "_ai", lambda: TextAI(origin="Stupava", destination="Nitra", weekdays=[1], transport="train", not_covered=["Okrem <b>8.</b>"]))
    page = client.post(URL, data={"akcia": "zadanie", "prompt": "x"}).text
    assert "ešte ho doplň. Účel" in page and 'value="Nitra"' in page and "Okrem &lt;b&gt;" in page and travel_plans.plans() == []
