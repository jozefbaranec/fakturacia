"""Meal allowance abroad by country (§ 13), rates in other currencies and their exchange."""
from datetime import date, datetime
from decimal import Decimal as D

import pytest
from starlette.datastructures import FormData

from app import db, exchange_rates, places, travel, travel_export
from app import travel_rules as rules
from app.country_rates import COUNTRIES
from app.main import app
from tests.test_travel import abroad, firm, form, jana, join  # noqa: F401
from tests.test_travel_summary import sheets
from tests.web_client import FormClient

CZ = ("600", "CZK", "24,357")


def t(text):
    return datetime.fromisoformat(f"2026-12-{text}")


def days(*stays, back, start="10T00:00", end="13T00:00"):
    found = rules.allowance(t(start), t(end), rules.PUBLISHED,
                            abroad=rules.Abroad(tuple(rules.Stay(c, t(at), D(rate)) for c, at, rate in stays), t(back)))
    return [(d.country, d.meals_abroad) for d in found]


def test_country_with_the_most_hours_of_the_day():
    assert days(("Česko", "10T06:40", "24"), ("Nemecko", "10T11:30", "45"), ("Česko", "12T10:00", "24"), back="12T22:00") == [
        ("Nemecko", 45), ("Nemecko", 45), ("Česko", 24)]


def test_hours_of_all_countries_count_together():
    # 4 + 5 hours abroad: half of the rate of the one with 5
    assert days(("Rakúsko", "10T08:00", "45"), ("Maďarsko", "10T12:00", "39"), back="10T17:00")[0] == ("Maďarsko", D("19.50"))


def test_transit_there_and_back_counts_together():
    assert days(("Česko", "10T06:00", "24"), ("Nemecko", "10T09:00", "45"), ("Česko", "10T14:00", "24"), back="10T17:00")[0] == ("Česko", D("12"))


@pytest.mark.parametrize("order", [("Rakúsko", "Maďarsko"), ("Maďarsko", "Rakúsko")])
def test_equal_hours_use_the_better_rate(order):
    rate = {"Rakúsko": "45", "Maďarsko": "39"}
    stays = [(c, at, rate[c]) for c, at in zip(order, ("10T08:00", "10T12:00"))]
    assert days(*stays, back="10T16:00")[0] == ("Rakúsko", D("22.50"))


def test_day_at_home_after_the_return():
    assert days(("Rakúsko", "10T08:00", "45"), back="11T00:00")[1:] == [("", 0), ("", 0)]


def test_published_rates():
    assert len(COUNTRIES) == 193
    assert {c: (r.amount, r.currency) for c, r in COUNTRIES.items() if c in ("Nemecko", "Česko", "Poľsko", "Švajčiarsko", "Bosna a Hercegovina")} == {
        "Nemecko": (45, "EUR"), "Česko": (600, "CZK"), "Poľsko": (37, "EUR"), "Švajčiarsko": (80, "CHF"), "Bosna a Hercegovina": (40, "EUR")}
    names = list(COUNTRIES)
    assert names.index("Cyprus") < names.index("Česko") < names.index("Dánsko") and names.index("Španielsko") < names.index("Švédsko")


# ---------- saving ----------

def berlin(jana, **changes):
    return join(form(jana, starts_at="2026-12-10T06:00", ends_at="2026-12-12T20:00", destination="Berlín"),
                abroad(("Česko", "2026-12-12T13:30", *CZ), ("Česko", "2026-12-10T06:40", *CZ), ("Nemecko", "2026-12-10T11:30"),
                       **{"back": "2026-12-12T19:20", "country": "Nemecko"} | changes))


def test_trip_through_more_countries(jana):
    trip = travel.load(travel.save(None, berlin(jana)))
    assert [(s["country"], s["entered"][8:], s["eur"]) for s in trip.stays] == [
        ("Česko", "10T06:40", D("24.6336")), ("Nemecko", "10T11:30", 45), ("Česko", "12T13:30", D("24.6336"))]
    assert (trip.country, trip.countries, trip.total) == ("Nemecko", "Česko, Nemecko", 135)
    table = sheets(travel_export.export("2026-12"))["Stravné"]
    assert [r[table[0].index("Sadzba krajiny")] for r in table[1:]] == ["Nemecko"] * 3

    client = FormClient(app, base_url="http://127.0.0.1")
    detail = client.get(f"/p/firma/cesty/{trip.id}").text
    assert "Česko od 10.12.2026 06:40 (600 CZK na deň, čo je 24,6336" in detail and "pri kurze 24,357)" in detail and "návrat do SR 12.12.2026 19:20" in detail
    assert client.get(f"/p/firma/cesty/{trip.id}/upravit").text.count("data-stay>") == 3
    copy = client.get(f"/p/firma/cesty/nova?kopia={trip.id}").text
    assert copy.count("data-stay>") == 3 and "2026-12-10T06:40" not in copy
    assert client.get(f"/p/firma/cesty/vykaz/2026-12/{jana}").content.startswith(b"%PDF")
    before = travel.load(trip.id).row
    travel.save(trip.id, form(jana))  # without a country it is a trip in Slovakia
    assert travel.load(trip.id).stays == [] and before["stays_json"] != "[]"


@pytest.mark.parametrize("changes, error", [
    ({"back": "2026-12-12T21:00"}, r"\(12\. 12\. 2026 21:00\) nemôže byť po konci"), ({"back": "2026-12-12T13:00"}, r"\(12\. 12\. 2026 13:00\) musí byť po vstupe do krajiny Česko"),
    ({"back": "0226-12-12T19:20"}, "Návrat do SR: skontroluj rok"), ({"back": ""}, "Návrat do SR"),
    ({"pocket": "41"}, "40 %"), ({"country": "Poľsko"}, "chýba cieľ Poľsko"),
])
def test_wrong_countries(jana, changes, error):
    with pytest.raises(ValueError, match=error):
        travel.save(None, berlin(jana, **changes))


@pytest.mark.parametrize("stays, error", [
    ([("Rakúsko", "2026-12-10T07:00")], r"Rakúsko: vstup do krajiny \(10\. 12\. 2026 07:00\) nemôže byť pred začiatkom"),
    ([("Rakúsko", "0226-12-10T09:00")], "Rakúsko, vstup do krajiny: skontroluj rok"), ([("Rakúsko", "")], "Rakúsko, vstup"), ([("Rakúsko", "2026-12-10T09:00", "")], "Rakúsko, stravné"),
    ([("Česko", "2026-12-10T09:00", "600", "CZK", "")], "Česko, kurz CZK"),
    ([("Rakúsko", "2026-12-10T09:00"), ("Česko", "2026-12-10T09:00", *CZ)], "v rovnakom čase"),
    ([("Rakúsko", "2026-12-10T09:00"), ("Česko", "2026-12-10T10:00", *CZ), ("Rakúsko", "2026-12-10T11:00", "46")], "rovnaké"),
])
def test_wrong_stays(jana, stays, error):
    with pytest.raises(ValueError, match=error):
        travel.save(None, join(form(jana), abroad(*stays, back="2026-12-10T15:00")))


def test_refused_form_keeps_the_countries(jana):
    client = FormClient(app, base_url="http://127.0.0.1")
    page = client.post("/p/firma/cesty/nova", data={"crew": str(jana), "country": "Nemecko", "stay_country": ["Česko", "Nemecko"],
                       "stay_entered": ["2026-12-10T06:40", ""], "stay_rate": ["600", "45"], "stay_currency": ["CZK", "EUR"], "stay_exchange": ["24,357", ""]}).text
    assert page.count("data-stay>") == 2 and "2026-12-10T06:40" in page and "24,357" in page


def test_default_pocket_money(jana):
    client = FormClient(app, base_url="http://127.0.0.1")
    assert "Predvolené vreckové je uložené" in client.post("/p/firma/cesty/vreckove", data={"pocket_percent": "12,5"}).text
    assert 'name="pocket_percent" value="12,5"' in client.get("/p/firma/cesty/nova").text
    assert 'name="pocket_percent" value="12.5"' in client.get("/p/firma/cesty/pravidelne").text
    assert "najviac 40" in client.post("/p/firma/cesty/vreckove", data={"pocket_percent": "50"}).text
    assert db.get_settings()["travel_pocket_percent"] == "12.5"


def test_country_of_a_frequent_route(jana):
    trip = travel.load(travel.save(None, berlin(jana)))
    travel.add_route(trip)
    [route] = travel.routes()
    assert route["country"] == "Nemecko" and travel.route_of(trip) is None
    page = FormClient(app, base_url="http://127.0.0.1").get("/p/firma/cesty/nova").text
    assert 'data-country="Nemecko"' in page


# ---------- exchange rates ----------

@pytest.fixture
def bank(monkeypatch):
    asked = []

    def download(currency, first, last):
        asked.append((currency, first, last))
        return "KEY,TIME_PERIOD,OBS_VALUE\nx,2026-10-29,24.1\nx,2026-10-30,24.353\n"
    monkeypatch.setattr(exchange_rates, "_cache", {})
    monkeypatch.setattr(exchange_rates, "_download", download)
    return asked


def test_rate_of_the_first_day_of_the_month(bank):
    # 1 November is a Sunday
    assert exchange_rates.for_trip("CZK", date(2026, 11, 20)) == exchange_rates.for_trip("CZK", date(2026, 11, 3)) == D("24.353")
    assert bank == [("CZK", date(2026, 10, 22), date(2026, 11, 1))]


def test_unavailable_rate(bank, monkeypatch):
    with pytest.raises(exchange_rates.ExchangeError, match="ešte nie je známy"):
        exchange_rates.for_trip("CZK", date(date.today().year + 1, 12, 5))
    monkeypatch.setattr(exchange_rates, "_download", lambda *a: "KEY,TIME_PERIOD,OBS_VALUE\n")
    with pytest.raises(exchange_rates.ExchangeError, match="nepodarilo načítať"):
        exchange_rates.for_trip("CZK", date(2026, 11, 5))


def test_rate_for_the_form(firm, bank):
    client = FormClient(app, base_url="http://127.0.0.1")
    assert client.get("/p/firma/cesty/kurz?mena=CZK&den=2026-11-05").json() == {"rate": "24,353"}
    assert client.get("/p/firma/cesty/kurz?mena=XXX&den=2026-11-05").status_code == 404


# ---------- countries by the destination ----------

@pytest.mark.parametrize("destination, expected", [
    ("Berlin", ["Nemecko"]), ("BERLÍN", ["Nemecko"]), ("10115 Berlin Mitte", ["Nemecko"]), ("A-1010 Wien", ["Rakúsko"]),
    ("Berlin, Praha", ["Nemecko", "Česko"]), ("Viedeň a Graz", ["Rakúsko"]), ("Brno – Wrocław - Berlin", ["Česko", "Poľsko", "Nemecko"]),
    ("Kolín", ["Česko"]), ("Kolín nad Rýnom", ["Nemecko"]), ("Bosna a Hercegovina", ["Bosna a Hercegovina"]), ("Baden-Baden", ["Nemecko"]),
    ("Hotel Praha, Košice", []), ("Most pri Bratislave", []), ("Mníchova Lehota", []), ("Žilina", []), ("", []), ("1", []), ("A a B", []),
])
def test_countries_by_destination(destination, expected):
    assert places.countries(destination) == expected


def test_places_belong_to_known_countries():
    assert set(places._PLACES) <= set(COUNTRIES)
    names = [places._words(p) for text in places._PLACES.values() for p in text.split(",")]
    assert all(names)
    by_country = {}
    for country, text in places._PLACES.items():
        for p in text.split(","):
            assert by_country.setdefault(places._words(p), country) == country


def test_destination_for_the_form(firm):
    client = FormClient(app, base_url="http://127.0.0.1")
    assert client.get("/p/firma/cesty/krajiny", params={"kam": "Berlin, Praha"}).json() == {"countries": ["Nemecko", "Česko"]}


def test_missing_country_of_the_destination_is_reported(jana):
    def reported(trip_form):
        return [w for w in travel.load(travel.save(None, trip_form)).warnings if "chýba medzi krajinami" in w]
    [warning] = reported(form(jana, destination="Berlin"))
    assert "Nemecko" in warning
    assert not reported(form(jana, destination="Žilina")) and not reported(berlin(jana))
    [warning] = reported(FormData([(k, "Berlin, Varšava" if k == "destination" else v) for k, v in berlin(jana).multi_items()]))
    assert "Poľsko" in warning and "Nemecko" not in warning
