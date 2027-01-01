"""Journal of changes and its undo (app/journal.py, app/history.py)."""

import json
import re
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from lxml import html

from app import backups, bank_payments, db, history, history_labels, invoices, journal, logbook, profiles, received, travel
from app.banks import Movement
from app.filters import FilterRoute
from app.main import app
from tests.test_received import xml
from tests.web_client import FormClient

P = "/p/firma"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    token = db.use(profiles.create("Firma", "firma", {"company_ico": "12345678"}).path)
    yield FormClient(app, follow_redirects=False)
    db.release(token)


def contents():
    """Everything in the database except for the journal."""
    with db.tx() as c:
        return {t.name: sorted(map(repr, (tuple(r) for r in c.execute(f"SELECT * FROM {t.name}"))))
                for t in journal.tables(c).values()}


def last() -> history.Change:
    return history.find()[0][0]


def post(client, url, data=None, **kwargs):
    response = client.post(P + url, data=data, **kwargs)
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert "err=" not in location, location
    return location


def undo(client, change_id=None) -> str:
    """Error shown to the user, empty when it worked."""
    location = client.post(f"{P}/historia/{change_id or last().id}/vratit").headers["location"]
    page = html.fromstring(client.get(location).text)
    return "".join(page.xpath('//div[@class="flash err"]/text()'))


def partner(client, name="Odberateľ") -> int:
    post(client, "/partneri/novy", {"name": name, "ico": "87654321"})
    return travel.rows("SELECT max(id) AS id FROM partners")[0]["id"]


def invoice_form(partner_id, number="20260001", price="100", **values):
    return {"number": number, "partner_id": str(partner_id), "issue_date": "2026-05-04", "delivery_date": "2026-05-04",
            "due_date": "2026-05-18", "currency": "EUR", "vat_regime": "domestic", "qr_code": "by_square", "pdf_language": "sk",
            "desc": ["Práca", "Materiál"], "qty": ["1", "2"], "unit": ["ks", "ks"], "price": [price, "5"], "vat": ["23", "23"]} | values


def new_invoice(client, partner_id=None, **values) -> int:
    location = post(client, "/faktury/nova", invoice_form(partner_id or partner(client), **values))
    return int(re.search(r"/faktury/(\d+)", location)[1])


def test_everything_has_a_name():
    """A new route, table or column fails here until it is named in app/history_labels.py."""
    posts = {r.path for r in app.routes if isinstance(r, FilterRoute) and "POST" in r.methods}
    assert posts - history_labels.ACTIONS.keys() - history_labels.UNRECORDED == set()
    assert history_labels.ACTIONS.keys() - {r.path for r in app.routes if isinstance(r, FilterRoute)} == set()
    assert db.DEFAULT_SETTINGS.keys() == history_labels.SETTINGS.keys()


def test_every_table_is_recorded_and_named(client):
    with db.tx() as c:
        tables = journal.tables(c)
        assert journal.is_installed(c)
    assert tables.keys() == history_labels.TABLES.keys()
    assert {t for _, group in history_labels.AREAS.values() for t in group} == tables.keys()
    columns = {c for t in tables.values() for c in t.columns}
    assert columns - history_labels.COLUMNS.keys() - history_labels.TECHNICAL == set()


def test_invoice_edit_is_undone_and_done_again(client):
    invoice_id = new_invoice(client)
    before = contents()
    location = post(client, f"/faktury/{invoice_id}/upravit", invoice_form(1, price="150", note="Nová"))
    after = contents()
    change = last()
    assert (change.label, change.subject) == ("Úprava faktúry", "Faktúra 20260001")
    assert ("Cena bez DPH", "100,00", "150,00") in [v for e in change.entries for v in e.values]
    assert "Materiál" not in [e.title for e in change.entries]  # saved again without a change
    # the button right after the change
    [form] = html.fromstring(client.get(location).text).xpath('//div[contains(@class, "undo")]//form')
    assert form.get("action") == f"{P}/historia/{change.id}/vratit"
    assert undo(client) == ""
    assert contents() == before
    assert last().label == "Vrátené späť: Úprava faktúry"
    assert undo(client, change.id) == "Táto zmena je už vrátená."
    assert undo(client) == ""
    assert contents() == after
    assert last().label == "Znova vykonané: Úprava faktúry"
    assert undo(client, change.id) == "" and contents() == before


def test_deleted_invoice_returns_with_payments_even_after_a_new_one(client):
    partner_id = partner(client)
    invoice_id = new_invoice(client, partner_id)
    post(client, f"/faktury/{invoice_id}/uhrady", {"amount": "20", "payment_date": "2026-05-10", "payment_key": "a" * 32})
    before = invoices.load(invoice_id)
    post(client, f"/faktury/{invoice_id}/zmazat")
    deleted = last()
    other = new_invoice(client, partner_id, number="20260002")
    assert undo(client, deleted.id) == ""
    assert invoices.load(invoice_id) == before and len(before.payments) == 1
    assert invoices.load(other).number == "20260002"
    assert not travel.rows("SELECT * FROM deleted_invoice_numbers")


def test_undone_new_invoice_keeps_its_number_used(client):
    invoice_id = new_invoice(client)
    assert undo(client) == ""
    assert invoices.load(invoice_id) is None
    assert [r["number"] for r in travel.rows("SELECT number FROM deleted_invoice_numbers")] == ["20260001"]
    assert undo(client) == "" and invoices.load(invoice_id)


def test_later_records_prevent_the_undo(client):
    partner_id = partner(client)
    added = last().id
    invoice_id = new_invoice(client, partner_id)
    issued = last().id
    before = contents()
    assert "väzba" in undo(client, added)
    post(client, f"/faktury/{invoice_id}/uhrady", {"amount": "20", "payment_date": "2026-05-10", "payment_key": "a" * 32})
    paid = contents()
    assert "väzba" in undo(client, issued)  # the payment must not disappear with it
    assert contents() == paid
    assert undo(client) == "" and contents() == before
    post(client, f"/faktury/{invoice_id}/upravit", invoice_form(partner_id, price="150"))
    assert "Najprv vráť novšiu zmenu: Úprava faktúry" in undo(client, issued)
    assert undo(client) == "" and undo(client, issued) == "" and undo(client, added) == ""


def test_number_used_again_prevents_the_undo(client):
    partner_id = partner(client)
    invoice_id = new_invoice(client, partner_id)
    post(client, f"/faktury/{invoice_id}/zmazat")
    deleted = last().id
    new_invoice(client, partner_id)
    before = contents()
    assert "rovnakým číslom" in undo(client, deleted)
    assert contents() == before


def test_sent_invoice_is_not_changed(client):
    partner_id = partner(client)
    invoice_id = new_invoice(client, partner_id)
    post(client, f"/faktury/{invoice_id}/upravit", invoice_form(partner_id, price="150"))
    edited = last().id
    with db.tx() as c:
        c.execute("INSERT INTO peppol_documents (invoice_id, connector, test, sender, receiver, xml, state) "
                  "VALUES (?, 'x', 0, '', '', x'00', 'pending')", (invoice_id,))
    assert undo(client, edited) == invoices.SENT_LOCK
    assert last().problem


def test_sending_cannot_be_undone(client):
    invoice_id = new_invoice(client)
    token = journal.begin(journal.Action(name="/faktury/{invoice_id}/odoslat"))
    invoices.record_delivery(invoice_id, ["a@example.com"], reached=True, append=False)
    journal.end(token)
    assert last().problem == undo(client) == "Odoslaný e-mail sa nedá vziať späť."


def test_currency_of_a_paid_invoice_is_not_changed(client):
    partner_id = partner(client)
    invoice_id = new_invoice(client, partner_id)
    payment = {"amount": "20", "payment_date": "2026-05-10"}
    post(client, f"/faktury/{invoice_id}/uhrady", payment | {"payment_key": "a" * 32})
    post(client, f"/faktury/{invoice_id}/uhrady/{invoices.load(invoice_id).payments[0].id}/zmazat")
    removed = last().id
    post(client, f"/faktury/{invoice_id}/upravit", invoice_form(partner_id, currency="USD", qr_code="none"))
    edited = last().id
    assert "Mena faktúry sa odvtedy zmenila" in undo(client, removed)
    post(client, f"/faktury/{invoice_id}/uhrady", payment | {"payment_key": "b" * 32})
    assert "Mena faktúry s evidovanými úhradami" in undo(client, edited)


def test_bank_payment_is_not_assigned_twice(client):
    partner_id = partner(client)
    first, second = (new_invoice(client, partner_id, number=n) for n in ("1", "2"))
    bank_payments.store("test", "SK1", [Movement("x", date(2026, 5, 6), Decimal("50"), "EUR", "Platiteľ", "", "", "")])
    [payment] = bank_payments.list_all()
    post(client, f"/banka/{payment.id}/priradit", {"invoice_id": first, "amount": "50"})
    assert undo(client) == "" and not invoices.load(first).payments
    assert undo(client) == ""
    post(client, f"/banka/{payment.id}/uhrady/{invoices.load(first).payments[0].id}/zrusit")
    released = last().id
    post(client, f"/banka/{payment.id}/priradit", {"invoice_id": second, "amount": "50"})
    assert "už priradená k inej faktúre" in undo(client, released)
    assert len(invoices.load(second).payments) == 1


def test_settings_record_only_real_changes(client):
    values = db.get_settings()
    post(client, "/nastavenia", values | {"company_city": "Žilina"})
    [city] = [e for e in last().entries if e.title == "Mesto"]
    assert city.values[0][2] == "Žilina"
    count = len(history.find()[0])
    post(client, "/nastavenia", db.get_settings())
    assert len(history.find()[0]) == count
    post(client, "/nastavenia", db.get_settings() | {"company_city": "Košice"})
    assert undo(client) == "" and db.get_settings()["company_city"] == "Žilina"
    db.save_settings({"license_notice_hidden": "2026"})
    assert last().label.startswith("Vrátené späť")


def test_uploaded_document_with_its_file(client):
    data = xml()
    found = received.upload(data, foreign=True)
    received.mark_seen(found.id)
    post(client, f"/prijate/{found.id}/zmazat")
    assert undo(client) == "" and received.load(found.id).xml == data
    # files of old changes are not kept forever
    post(client, f"/prijate/{found.id}/zmazat")
    with db.tx() as c:
        c.execute("UPDATE history_changes SET at = ?", ((datetime.now() - timedelta(days=91)).isoformat(timespec="seconds"),))
    again = last().id
    partner(client)
    assert "už neuchováva" in undo(client, again)


TRIP = {"starts_at": "2026-05-04T08:00", "ends_at": "2026-05-04T16:00", "origin": "Bratislava", "destination": "Žilina",
        "purpose": "Rokovanie", "transport": "train"}


def new_trip(client) -> int:
    if not travel.people():
        post(client, "/cesty/ludia", {"name": "Jana Vymyslená", "role": "employee"})
    post(client, "/cesty/nova", TRIP | {"crew": [str(travel.people()[0]["id"])]})
    return travel.rows("SELECT max(id) AS id FROM travel_trips")[0]["id"]


def test_trip_and_closed_month(client):
    trip_id = new_trip(client)
    added = last()
    assert added.subject == "Cesta Bratislava – Žilina, 04.05.2026"
    before = contents()
    post(client, f"/cesty/{trip_id}/zmazat")
    assert undo(client) == "" and contents() == before
    post(client, "/cesty/mesiac/2026-05/uzavriet")
    closed = contents()
    for change in (added.id, last().id - 1):
        assert "uzavretý" in undo(client, change)
    assert contents() == closed
    assert undo(client) == "" and not travel.is_closed("2026-05")
    assert undo(client, added.id) == "" and travel.load(trip_id) is None


def test_trip_is_not_returned_into_a_closed_month(client):
    trip_id = new_trip(client)
    post(client, f"/cesty/{trip_id}/zmazat")
    deleted = last().id
    post(client, "/cesty/mesiac/2026-05/uzavriet")
    assert "uzavretý" in undo(client, deleted) and travel.load(trip_id) is None


def test_ride_of_the_logbook(client):
    new_trip(client)
    post(client, "/cesty/sluzobne", {"name": "Auto", "plate": "BA001AA", "started_on": "2026-01-01", "started_km": "100"})
    ride = {"car_id": str(logbook.cars()[0]["id"]), "driver_id": str(travel.people()[0]["id"]), "starts_at": "2026-05-05", "ends_at": "2026-05-05",
            "origin": "A", "destination": "B", "purpose": "Nákup", "km_start": "100", "km_end": "150"}
    logbook.save_ride(None, ride)
    [found] = logbook.rides(int(ride["car_id"]))
    post(client, f"/cesty/kniha-jazd/jazdy/{found['id']}/zmazat")
    assert undo(client) == "" and logbook.rides(int(ride["car_id"])) == [found]


def test_failed_write_leaves_no_trace(client):
    count = len(history.find()[0])
    with pytest.raises(RuntimeError), db.tx() as c:
        c.execute("INSERT INTO partners (name) VALUES ('X')")
        raise RuntimeError
    assert len(history.find()[0]) == count
    assert not travel.rows("SELECT * FROM history_rows WHERE change_id IS NULL")


def test_replaced_row_is_recorded(client):
    with db.tx() as c:
        c.execute("INSERT INTO deleted_invoice_numbers VALUES ('1', '2026-01-01')")
        c.execute("INSERT OR REPLACE INTO deleted_invoice_numbers VALUES ('1', '2026-02-02')")
    rows = travel.rows("SELECT old FROM history_rows WHERE source = 'deleted_invoice_numbers' ORDER BY id")
    assert [json.loads(r["old"])["issue_date"] for r in rows if r["old"]] == ["2026-01-01"]


def test_change_from_another_schema_is_only_shown(client):
    partner(client)
    with db.tx() as c:
        c.execute("UPDATE history_changes SET version = version - 1")
    assert "staršej verzie" in undo(client) and "Pridanie partnera" in client.get(P + "/historia").text


def test_missing_change(client):
    partner(client)
    assert client.post(P + "/historia/999/vratit").status_code == 404
    # a made-up address offers nothing
    assert "Vrátiť späť" not in client.get(P + "/faktury?msg=Hotovo&zmena=999").text


def test_button_works_with_a_relative_data_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(db, "DATA_DIR", Path("data-demo"))
    profiles.create("Firma", "firma")
    client = FormClient(app, follow_redirects=False)
    location = post(client, "/partneri/novy", {"name": "Nový"})
    assert "Vrátiť späť" in client.get(location).text


def test_pages_and_areas(client, monkeypatch):
    monkeypatch.setattr(history, "PAGE", 2)
    for name in ("Prvý", "Druhý", "Tretí"):
        partner(client, name)
    page = client.get(P + "/historia?oblast=partneri").text
    assert "Tretí" in page and "Prvý" not in page and "strana=2" in page
    assert "Prvý" in client.get(P + "/historia?oblast=partneri&strana=2").text
    assert "žiadne zmeny" in client.get(P + "/historia?oblast=banka").text


def test_panel_over_other_pages(client):
    """What history.js relies on."""
    page = html.fromstring(client.get(P + "/partneri").text)
    assert page.xpath('//header//a[@data-history]/@href') == [P + "/historia"]
    assert page.xpath('//script[contains(@src, "history.js")]')
    partner(client, "Prvý")
    page = html.fromstring(client.get(P + "/historia?oblast=partneri").text)
    assert not page.xpath('//script[contains(@src, "history.js")]')
    content, = page.xpath("//*[@data-history-content]")
    assert "Prvý" in content.text_content()
    assert content.xpath('.//form[contains(@action, "/vratit")]//input[@name="_csrf"]')
    assert all("/historia?" in href for href in content.xpath(".//a/@href"))
    assert client.get("/firmy").text.count("history.js") == 0


def test_text_of_the_user_is_escaped(client):
    partner(client, "<script>alert(1)</script>")
    assert "<script>alert(1)" not in client.get(P + "/historia?oblast=").text


def test_mailed_copy_has_no_deleted_files(client):
    found = received.upload(xml(), foreign=True)
    received.delete(found.id)
    path = db.current_path()
    with profiles.snapshot(path) as snapshot:
        token = db.use(snapshot, temporary=True)
        try:
            count = travel.rows("SELECT count(*) AS n FROM history_rows")[0]["n"]
            travel.trim_files(backups.MAX_TRAVEL_FILES)
            assert not travel.rows("SELECT 1 FROM history_files WHERE data IS NOT NULL")
            assert travel.rows("SELECT count(*) AS n FROM history_rows")[0]["n"] == count
            with db.tx() as c:
                assert journal.is_installed(c)
        finally:
            db.release(token)
    assert travel.rows("SELECT 1 FROM history_files WHERE data IS NOT NULL")


def test_upgrade_records_later_changes_only(tmp_path, monkeypatch):
    path = tmp_path / "stara.sqlite"
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRATIONS", db.MIGRATIONS[:16])
        db.init(path, cache=False)
    with closing(db.connect(path)) as c:
        c.execute("INSERT INTO partners (name) VALUES ('Starý')")
        c.commit()
    token = db.use(path, temporary=True)
    try:
        assert history.find() == ([], False)
        with db.tx() as c:
            c.execute("UPDATE partners SET name = 'Nový'")
        assert last().entries[0].values == [("Názov", "Starý", "Nový")]
    finally:
        db.release(token)
