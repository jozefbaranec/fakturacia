"""Release regressions with a synthetic company and no external services."""
import io
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from zipfile import ZipFile

import pytest
from starlette.datastructures import FormData

from app import backups, db, logbook, mailer, pdf, receipts, travel, travel_export, travel_plans
from app import travel_rules as rules
from tests.test_logbook import car as company_car, client, trip  # noqa: F401
from tests.test_receipts import FakeAI, found, photo
from tests.test_travel import abroad, add, by_car, car, firm, form, jana, join, peter  # noqa: F401
from tests.test_travel_plans import form as plan
from tests.test_travel_summary import sheets, text_of


@pytest.mark.parametrize("minutes,expected", [
    (299, "0"), (300, "9.80"), (720, "9.80"), (721, "14.60"), (1080, "14.60"), (1081, "21.70"),
])
def test_meal_boundaries(minutes, expected):
    start = datetime(2026, 12, 10, 3)
    [day] = rules.allowance(start, start + timedelta(minutes=minutes), rules.PUBLISHED)
    assert day.total == D(expected)


@pytest.mark.parametrize("minutes,expected", [(360, "11.25"), (361, "22.50"), (720, "22.50"), (721, "45")])
def test_foreign_boundaries(minutes, expected):
    start = datetime(2026, 12, 10, 3)
    end = start + timedelta(minutes=minutes)
    [day] = rules.allowance(start, end, rules.PUBLISHED, abroad=rules.Abroad((rules.Stay("Rakúsko", start, D("45")),), end))
    assert day.total == D(expected) and not day.meals


def test_changing_rate_across_midnight(jana):
    i = travel.save(None, form(jana, starts_at="2026-11-30T06:00", ends_at="2026-12-02T00:00"))
    assert [d.total for d in travel.load(i).share(jana).days] == [D("13.80"), D("21.70")]
    assert travel.whole_month("2026-12").total == D("35.50")


@pytest.mark.parametrize("km", ["-0.1", "20000.1"])
def test_validate_distance_before_rounding(jana, car, km):
    with pytest.raises(ValueError, match="20000"):
        travel.save(None, by_car(car, jana, special_km=km))


def test_late_ai_cannot_replace_another_receipt(firm):
    [original], _ = receipts.upload([("A.pdf", b"%PDF-1")], "company")

    class Delayed:
        def ask(self, *args):
            receipts.delete(original)
            receipts.upload([("B.pdf", b"%PDF-2")], "company")
            return {"documents": [found(), found()]}

    with pytest.raises(ValueError, match="medzitým"):
        receipts.read(Delayed(), original)
    assert travel.rows("SELECT filename, state, found_json FROM travel_receipts") == [
        {"filename": "B.pdf", "state": "new", "found_json": "{}"}]


def test_simultaneous_ai_requests_and_manual_crop(firm):
    [i], _ = receipts.upload([("a.png", photo())], "company")

    class Delayed:
        def ask(self, *args):
            with pytest.raises(ValueError, match="číta"):
                receipts.read(FakeAI(found()), i)
            receipts.set_crop(i, "10,10,110,110")
            return {"documents": [found()]}

    with pytest.raises(ValueError, match="medzitým"):
        receipts.read(Delayed(), i)
    assert receipts.file(i, True)["crop"] == "10,10,110,110"
    assert receipts.read(FakeAI(found()), i) == [i]


def test_crew_failure_rolls_back_whole_trip(jana, car):
    with db.tx() as c:
        c.execute("CREATE TRIGGER fail BEFORE INSERT ON travel_crew BEGIN SELECT RAISE(ABORT,'crew failed'); END")
    with pytest.raises(sqlite3.IntegrityError, match="crew failed"):
        travel.save(None, by_car(car, jana, fuel_source="receipt", refuel_on="2026-12-10", refuel_price="1.50", refuel_quantity="40"))
    assert not travel.refuels() and not travel.in_month("2026-12")


def test_regular_trips_are_one_transaction(jana):
    with db.tx() as c:
        c.execute("CREATE TRIGGER fail BEFORE INSERT ON travel_trips WHEN NEW.starts_at LIKE '2026-12-03%' "
                  "BEGIN SELECT RAISE(ABORT,'second failed'); END")
    with pytest.raises(sqlite3.IntegrityError, match="second failed"):
        travel_plans.create(plan(jana, days=["2026-12-01", "2026-12-03"]))
    assert not travel.in_month("2026-12") and not travel_plans.plans()


def test_stale_trip_cannot_change_closed_month(jana):
    i = travel.save(None, form(jana))
    stale = travel.load(i)
    travel.save(i, form(jana, starts_at="2026-11-10T08:00", ends_at="2026-11-10T16:00"))
    travel.close("2026-11")
    with pytest.raises(ValueError):
        travel.delete(stale)
    assert travel.load(i).month == "2026-11"


def test_repeated_logbook_submission(client, company_car):
    driver = travel.save_person(None, {"name": "Jana", "role": "employee"})
    saved = travel.load(trip(driver))
    values = FormData({"car_id": str(company_car), "driver_id": str(driver), "km_start": "10000", "km_end": "10100", "stop_place": "Nitra",
                       "stop_date": "2026-11-10", "stop_time": "08:20", "stop_km": "10050", "stop_left": "16:00"})
    logbook.add_trip_rides(saved, values)
    with pytest.raises(ValueError, match="už"):
        logbook.add_trip_rides(saved, values)
    assert logbook.month(company_car, "2026-11")["km"] == 100


def test_closed_logbook_rejects_cost_on_open_trip(client, company_car):
    driver = travel.save_person(None, {"name": "Jana", "role": "employee"})
    i = trip(driver, starts_at="2026-11-30T18:00", ends_at="2026-12-01T10:00")
    travel.close("2026-11")
    with pytest.raises(ValueError, match="uzavretý"):
        add(i, issued_on="2026-11-30", car_id=str(company_car))
    assert not logbook.costs(company_car, "2026-11")


@pytest.mark.parametrize("limit,retained", [(1000, 2), (6, 1)])
def test_restore_closed_month_and_compare_exports(jana, peter, car, tmp_path, monkeypatch, limit, retained):
    i = travel.save(None, by_car(car, jana, peter, starts_at="2026-11-10T08:00", ends_at="2026-11-10T16:00"))
    add(i, b"%PDF-1", issued_on="2026-11-10", person_id=str(peter))
    add(i, b"%PDF-2", issued_on="2026-11-10")
    travel.close("2026-11")
    sent = {}
    monkeypatch.setattr(backups, "MAX_TRAVEL_FILES", limit)
    monkeypatch.setattr(mailer, "setup_error", lambda *args: "")
    monkeypatch.setattr(mailer, "send", lambda **kw: sent.update(kw))
    backups.send_now(db.current_path(), date(2026, 12, 10))
    with ZipFile(io.BytesIO(sent["attachments"][0][1])) as z:
        restored = tmp_path / "restored.sqlite"
        restored.write_bytes(z.read("firma.sqlite"))
    token = db.use(restored)
    try:
        month = travel.whole_month("2026-11")
        assert month.closed and month.total == D("106.00")
        assert sum(bool(d["size"]) for d in month.trips[0].documents) == retained
        assert sheets(travel_export.export(month.month))["Súhrn"][-1][-1] == "106.00"
        data = pdf.build_travel_summary(month, db.supplier_snapshot(db.get_settings()))
        assert "106,00" in text_of(data)[1]
    finally:
        db.release(token)
    assert all(d["size"] for d in travel.load(i).documents)


@pytest.mark.parametrize("back,foreign,pocket,total", [
    ("15:00", "0", "1.125", "10.93"),
    ("15:01", "4.50", "2.25", "16.55"),
])
def test_austria_lunch_and_pocket(jana, back, foreign, pocket, total):
    i = travel.save(None, join(form(jana, starts_at="2026-12-10T04:00", ends_at="2026-12-10T22:00"),
                               abroad(("Rakúsko", "2026-12-10T09:00"), back=f"2026-12-10T{back}", pocket="10")))
    travel.save_free_meals(travel.load(i), {f"meal_{jana}_2026-12-10_lunch": "1"})
    share = travel.load(i).share(jana)
    [day] = share.days
    assert (day.meals, day.meals_abroad, share.pocket, share.total) == (D("9.80"), D(foreign), D(pocket), D(total))
    exported = sheets(travel_export.export("2026-12"))
    assert D(exported["Stravné"][1][-1]) == D(pocket)
    assert D(exported["Súhrn"][1][-1]) == D(total)
    assert D(exported["Súhrn"][1][-2]) == D(total) - D("9.80") - D(foreign) - D(pocket)


def test_pocket_rounded_per_trip_and_person_not_daily_or_monthly(jana, peter):
    for day in [10, 12]:
        start, end = f"2026-12-{day}T18:00", f"2026-12-{day + 1}T06:00"
        i = travel.save(None, join(form(jana, peter, starts_at=start, ends_at=end), abroad(("Rakúsko", start), back=end, pocket="10")))
        assert travel.load(i).share(jana).total == D("24.75")
    assert travel.whole_month("2026-12").total == D("99.00")


@pytest.mark.parametrize("trailer,basic,driver,total", [("0", "62.60", "92.84", "107.64"), ("1", "71.99", "102.23", "117.03")])
def test_two_fuel_prices_and_passenger_parking(jana, peter, car, trailer, basic, driver, total):
    from tests.test_travel import refuel, with_refuels

    a = refuel(car, price="1.499")
    b = refuel(car, price="1.528", data=b"%PDF-second")
    i = travel.save(None, with_refuels(by_car(car, jana, peter, special_km="50", trailer=trailer), a, b))
    add(i, b"%PDF-parking", person_id=str(peter))
    saved = travel.load(i)
    assert (saved.drive.km, saved.drive.basic, saved.drive.fuel, saved.drive.price) == (200, D(basic), D("20.44"), D("1.5135"))
    assert saved.share(jana).total == D(driver)
    assert saved.share(peter).total == D("14.80")
    assert saved.total == D(total)


def test_two_short_trips_remain_separate_for_ordinary_work(jana):
    for start, end in [("08:00", "11:00"), ("13:00", "16:00")]:
        travel.save(None, form(jana, starts_at=f"2026-12-10T{start}", ends_at=f"2026-12-10T{end}"))
    assert travel.whole_month("2026-12").total == 0


@pytest.mark.parametrize("version", [12, 13])
def test_upgrade_preserves_documents_and_closed_amounts(tmp_path, monkeypatch, version):
    from contextlib import closing

    from app import bank_payments, invoices, received
    from tests.test_banks import invoice, received as movement
    from tests.test_received import attachment, xml

    path = tmp_path / "firma.sqlite"
    original = xml(extra=attachment())
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRATIONS", db.MIGRATIONS[:version])
        token = db.use(path, temporary=True)
        try:
            with db.tx() as c:
                c.execute("INSERT INTO partners (name) VALUES ('Firma')")
            issued = invoice()
            bank = movement()
            bank_payments.assign(bank.id, issued, "30")
            doc = received.upload(original, foreign=True)
            received.save_payment(doc.id, "1.25", "2026-11-10")
            with db.tx() as c:
                c.execute("INSERT INTO peppol_documents (invoice_id, connector, test, sender, receiver, xml, state) "
                          "VALUES (?, 'fake', 0, 'a', 'b', ?, 'sent')", (issued, b"<Invoice/>"))
                if version == 13:
                    c.execute("INSERT INTO travel_people (name, role) VALUES ('Jana', 'employee')")
                    c.execute("INSERT INTO travel_trips (starts_at, ends_at, origin, destination, purpose, transport, "
                              "country, abroad_from, abroad_to, abroad_rate, pocket_percent) VALUES "
                              "(?1, ?2, 'Nitra', 'Viedeň', 'Porada', 'train', 'Rakúsko', ?1, ?2, '45', '10')",
                              ("2026-11-10T18:00", "2026-11-11T06:00"))
                    c.execute("INSERT INTO travel_crew (trip_id, person_id) VALUES (1, 1)")
                    c.execute("INSERT INTO travel_closed_months (month) VALUES ('2026-11')")
                    for n, values in enumerate(('{"foreign": "1", "country": "Česko", "abroad_rate": "25"}', '{"foreign": "", "country": "Česko"}'), 1):
                        c.execute("INSERT INTO travel_plans VALUES (?, ?)", (n, values))
                    c.execute("INSERT INTO travel_receipts (filename, mime, sha256, data) VALUES ('a.pdf', 'application/pdf', 'a', ?)",
                              (b"%PDF-a",))
        finally:
            db.release(token)

    token = db.use(path)
    try:
        [backup] = tmp_path.glob("firma.sqlite.bak-*")
        with closing(db.connect(backup)) as old:
            assert old.execute("PRAGMA user_version").fetchone()[0] == version
        with db.tx() as c:
            assert not c.execute("PRAGMA foreign_key_check").fetchall()
            assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert c.execute("SELECT xml FROM received_documents WHERE id=?", (doc.id,)).fetchone()[0] == original
            assert "invoice_payments_bank" in {r["name"] for r in c.execute("PRAGMA index_list(invoice_payments)")}
        inv = invoices.load(issued)
        assert inv.locked and inv.outstanding == 70 and inv.payments[0].bank_transaction_id == bank.id
        assert received.load(doc.id).paid_amount == D("1.25")
        if version == 13:
            assert receipts.file(1)["data"] == b"%PDF-a"
            [old] = travel.in_month("2026-11")
            assert (old.country, old.countries, old.abroad_to, old.stays[0]["entered"], old.stays[0]["eur"]) == (
                "Rakúsko", "Rakúsko", "2026-11-11T06:00", "2026-11-10T18:00", 45)
            assert [r["settings_json"] for r in travel.rows("SELECT settings_json FROM travel_plans ORDER BY id")] == [
                '{"country": "Česko", "abroad_rate": ""}', '{"country": "", "abroad_rate": ""}']
            assert travel.whole_month("2026-11").total == D("24.76")
            travel.reopen("2026-11")
            assert travel.whole_month("2026-11").total == D("24.75")
            travel.close("2026-11")
            assert travel.whole_month("2026-11").total == D("24.75")
    finally:
        db.release(token)
