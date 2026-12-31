"""Regressions found by the independent review of 2.4.0."""
from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest

from app import db, logbook, travel
from app import travel_rules as rules
from tests.test_logbook import client  # noqa: F401
from tests.test_travel import by_car, car, firm, form, jana, refuel, with_refuels  # noqa: F401

RATES = {"meals_5": "10", "meals_12": "15", "meals_18": "22", "car": "0.3", "motorcycle": "0.1"}


def test_exactly_five_domestic_hours_beside_foreign_ones():
    """10:20 in all and 5:20 abroad: subtracting rounded hours gave 4.999… hours in Slovakia and no allowance."""
    start = datetime(2026, 12, 10, 6)
    end = start + timedelta(hours=10, minutes=20)
    abroad = rules.Abroad(start + timedelta(hours=5), end, D("45"))
    [day] = rules.allowance(start, end, rules.PUBLISHED, abroad=abroad)
    assert (day.hours, day.meals, day.meals_abroad) == (5, D("9.80"), D("11.25"))


def test_average_of_three_fuel_prices_adds_no_cent(jana, car):
    """33 l × (1.666 + 1.667 + 1.667) / 3 is exactly 55 €, the rounded average gave 55.01 €."""
    vehicle = {"kind": "car", "norm": "cycles", "fuel": "petrol", "consumption": "6", "consumption_special": ""}
    prices = [D("1.666"), D("1.667"), D("1.667")]
    assert rules.drive(vehicle, day="2026-12-10", km=500, special_km=0, prices=prices, trailer=False,
                       rates=rules.PUBLISHED).fuel == D("55.00")


def test_month_closed_by_the_first_calculation_keeps_its_amounts(jana):
    """The statement may already be paid. The exact calculation is used once the month is opened."""
    travel.save(None, form(jana, starts_at="2026-11-10T06:00", ends_at="2026-11-10T16:20", foreign="1", country="Rakúsko",
                           abroad_from="2026-11-10T11:00", abroad_to="2026-11-10T16:20", abroad_rate="45", pocket_percent="0"))
    travel.close("2026-11")
    with db.tx() as c:
        c.execute("UPDATE travel_closed_months SET daily_rounding = 1")
    assert travel.whole_month("2026-11").total == D("11.25")
    travel.reopen("2026-11")
    assert travel.whole_month("2026-11").total == D("20.55")


def test_closed_month_keeps_the_fuel_of_the_first_calculation():
    vehicle = {"kind": "car", "norm": "cycles", "fuel": "petrol", "consumption": "6", "consumption_special": ""}
    assert rules.drive(vehicle, day="2026-12-10", km=500, special_km=0, prices=[D("1.666"), D("1.667"), D("1.667")],
                       trailer=False, rates=rules.PUBLISHED, legacy=True).fuel == D("55.01")


@pytest.mark.parametrize("table,columns", [
    ("partners", "name"), ("travel_routes", "priority, origin, destination"),
    ("travel_rates", "valid_from, meals_5, meals_12, meals_18, car, motorcycle"), ("travel_plans", "settings_json"),
])
def test_deleted_id_is_never_used_again(firm, table, columns):
    marks = ", ".join("1" for _ in columns.split(","))
    with db.tx() as c:
        old = c.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})").lastrowid
        c.execute(f"DELETE FROM {table} WHERE id = ?", (old,))
        assert c.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})").lastrowid > old


def test_old_page_cannot_delete_other_rates(firm):
    travel.add_rates(RATES | {"valid_from": "2027-01-01"})
    [old] = travel.rows("SELECT id FROM travel_rates")
    travel.delete_rates(old["id"])
    travel.add_rates(RATES | {"valid_from": "2027-02-01"})
    travel.delete_rates(old["id"])  # the button on a page opened before
    assert [r["valid_from"] for r in travel.rows("SELECT valid_from FROM travel_rates")] == ["2027-02-01"]


def test_saving_a_deleted_record_is_refused(jana, car):
    person = travel.save_person(None, {"name": "Eva", "role": "employee"})
    travel.delete_person(person)
    with pytest.raises(ValueError, match="neexistuje"):
        travel.save_person(person, {"name": "Eva Nová", "role": "employee"})
    company = {"name": "Vozidlo", "plate": "TT999TT", "started_on": "2026-11-01", "started_km": "1"}
    found = logbook.save_car(None, company)
    logbook.delete_car(found)
    with pytest.raises(ValueError, match="neexistuje"):
        logbook.save_car(found, company)


def test_partner_deleted_in_another_tab_is_not_reported_as_saved(client):
    with db.tx() as c:
        partner = c.execute("INSERT INTO partners (name) VALUES ('Firma')").lastrowid
        c.execute("DELETE FROM partners WHERE id = ?", (partner,))
    assert client.post(f"/p/firma/partneri/{partner}", data={"name": "Firma"}).status_code == 404
