import io
from contextlib import closing
from datetime import date
from decimal import Decimal
from threading import Event
from unittest.mock import MagicMock, Mock
from zipfile import ZipFile

import pypdf
import pytest

from app import backups, calc, db, gmail, invoices, mailer, profiles, updates
from app.main import app
from tests.web_client import FormClient


@pytest.fixture(autouse=True)
def isolated_data(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)


def _company(slug, **settings):
    profile = profiles.create(f"Firma {slug}", slug)
    token = db.use(profile.path)
    try:
        db.save_settings({"smtp_host": "smtp.example.sk", "smtp_from": f"{slug}@example.sk"} | settings)
        with db.tx() as conn:
            partner = conn.execute(
                "INSERT INTO partners (name) VALUES (?)", (f"Odberateľ {slug}",),
            ).lastrowid
        header = invoices.defaults_for_new(db.get_settings(), partner) | {"number": "FA/01"}
        invoice = invoices.save(
            None, header, [calc.Line("Práca", Decimal("1"), "ks", Decimal("100"), Decimal("23"))],
            refresh_snapshots=True,
        )
        invoices.save_payment(invoice, "20", "2026-01-02")
    finally:
        db.release(token)
    return profile


def test_daily_backups_are_independent_and_restore_from_archive(monkeypatch):
    active = _company("prva", smtp_from="Firma Prvá <prva@example.sk>", smtp_bcc="uctovnik@example.sk")
    _company("druha", email_provider="gmail", smtp_bcc="uctovnik@example.sk")
    profiles.archive("druha")
    monkeypatch.setenv("FAKTURACIA_SMTP_PASSWORD_PRVA", "test-smtp-secret")
    monkeypatch.setattr(gmail, "account", lambda slug: gmail.Account(f"{slug}@gmail.com", "id", "test-token"))
    gmail_send = Mock()
    monkeypatch.setattr(gmail, "send", gmail_send)
    smtp = MagicMock()
    smtp.__enter__.return_value = smtp
    monkeypatch.setattr(mailer.smtplib, "SMTP", Mock(return_value=smtp))

    with closing(db.connect(active.path)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("UPDATE settings SET value = 'Zmena vo WAL' WHERE key = 'default_note'")
        conn.commit()
        backups.check_due(date(2026, 12, 21))
        assert smtp.send_message.call_count == gmail_send.call_count == 1
        conn.execute("UPDATE partners SET name = 'Zmenený odberateľ'")
        conn.commit()
        backups.check_due(date(2026, 12, 21))
        assert smtp.send_message.call_count == gmail_send.call_count == 1
        backups.check_due(date(2026, 12, 22))
        assert smtp.send_message.call_count == 2 and gmail_send.call_count == 1
        assert smtp.send_message.call_args.kwargs["to_addrs"] == ["prva@example.sk"]
        # A physical rewrite with the same data must not trigger another backup.
        conn.execute("VACUUM")
        backups.check_due(date(2026, 12, 23))
        assert smtp.send_message.call_count == 2 and gmail_send.call_count == 1

    first_smtp = smtp.send_message.call_args_list[0]
    assert first_smtp.kwargs["to_addrs"] == ["prva@example.sk"]
    messages = [("prva", "prva@example.sk", first_smtp.args[0]),
                ("druha", "druha@gmail.com", gmail_send.call_args.args[1])]
    client = FormClient(app)
    for slug, address, message in messages:
        assert message["From"].addresses[0].addr_spec == message["To"].addresses[0].addr_spec == address
        assert "Cc" not in message and "Bcc" not in message
        html = message.get_body(("html",)).get_content()
        text = message.get_body(("plain",)).get_content()
        for part in (html, text):
            assert updates.LATEST_URL in part and f"{updates.PROJECT_URL}#in%C5%A1tal%C3%A1cia" in part
            assert "FA/01" in part and "Firmy → Import" in part and f"{slug}.sqlite" in part
        assert ("znova archivovať" in text) == (slug == "druha")
        attachment, = message.iter_attachments()
        assert attachment.get_filename() == f"zaloha-{slug}-2026-12-21.zip"
        with ZipFile(io.BytesIO(attachment.get_payload(decode=True))) as archive:
            base = "faktury/faktura_FA-01"
            assert set(archive.namelist()) == {f"{slug}.sqlite", "OBNOVA.txt", base + ".pdf", base + ".xml"}
            assert "Firmy → Import" in archive.read("OBNOVA.txt").decode()
            xml = archive.read(base + ".xml")
            assert f"Odberateľ {slug}".encode() in xml and b"FA/01" in xml
            invoice_pdf = pypdf.PdfReader(io.BytesIO(archive.read(base + ".pdf")))
            assert list(invoice_pdf.attachments.values()) == [[xml]]
            database = archive.read(f"{slug}.sqlite")
            assert b"test-token" not in database and b"test-smtp-secret" not in database
        restored = f"obnova-{slug}"
        response = client.post("/firmy/import", files={"file": (f"{slug}.sqlite", database)},
                               data={"slug": restored}, follow_redirects=False)
        assert response.status_code == 303 and profiles.exists(restored)
        with closing(db.connect(profiles.path_of(restored))) as conn:
            assert conn.execute("SELECT name FROM partners").fetchone()[0] == f"Odberateľ {slug}"
            assert conn.execute("SELECT amount FROM invoice_payments").fetchone()[0] == "20.00"
            if slug == "prva":
                assert conn.execute("SELECT value FROM settings WHERE key = 'default_note'").fetchone()[0] == "Zmena vo WAL"


def test_failed_delivery_gets_another_attempt_on_the_next_day(monkeypatch, caplog):
    for slug in ("prva", "druha", "bez-mailu"):
        profiles.create(slug, slug)
    for slug in ("prva", "druha"):
        token = db.use(profiles.path_of(slug))
        try:
            db.save_settings({"smtp_host": "smtp.example.sk", "smtp_user": f"{slug}@example.sk"})
        finally:
            db.release(token)
    attempted = []

    def send(**message):
        attempted.append(message["slug"])
        if attempted == ["druha"]:
            raise OSError("SMTP nedostupné")

    monkeypatch.setattr(mailer, "send", send)
    backups.check_due(date(2026, 12, 21))
    backups.check_due(date(2026, 12, 21))
    assert attempted == ["druha", "prva"]
    assert "Zálohovanie firmy druha zlyhalo" in caplog.text
    backups.check_due(date(2026, 12, 22))
    backups.check_due(date(2026, 12, 23))
    assert attempted == ["druha", "prva", "druha"]


def test_lifespan_checks_backups_on_startup(monkeypatch):
    checked = Event()
    check = Mock(side_effect=lambda *_: checked.set())
    monkeypatch.setattr(backups, "check_due", check)
    with FormClient(app) as client:
        assert checked.wait(timeout=2)
        assert client.get("/firmy").status_code == 200
    assert check.call_count == 1
    assert check.call_args.args[0] == date.today()
    assert check.call_args.args[1].is_set()


def test_external_origin_cannot_change_backup_sender():
    profiles.create("Firma", "prva")
    client = FormClient(app)
    response = client.post(
        "/p/prva/nastavenia", data={"smtp_from": "ina@example.sk"}, headers={"Origin": "https://example.sk"},
    )
    assert response.status_code == 403
    with closing(db.connect(profiles.path_of("prva"))) as conn:
        assert conn.execute("SELECT value FROM settings WHERE key = 'smtp_from'").fetchone()[0] == ""


def test_backup_now_sends_even_unchanged_data(monkeypatch):
    _company("prva")
    send = Mock()
    monkeypatch.setattr(mailer, "send", send)
    client = FormClient(app)
    for _ in range(2):
        response = client.post("/p/prva/nastavenia/zaloha")
        assert response.status_code == 200 and "odoslaná" in response.json()["message"]
    assert send.call_count == 2
    message = send.call_args.kwargs
    assert message["to_self"] and message["slug"] == "prva"
    with ZipFile(io.BytesIO(message["attachments"][0][1])) as archive:
        assert "prva.sqlite" in archive.namelist()
    # The daily check counts it as the last sent backup.
    backups.check_due(date.max)
    assert send.call_count == 2


def test_invoices_with_the_same_file_name_do_not_overwrite_each_other(monkeypatch):
    profile = _company("prva")
    token = db.use(profile.path)
    try:
        for number in ("fa-01", "2026002"):
            header = invoices.defaults_for_new(db.get_settings(), 1) | {"number": number}
            invoices.save(None, header, [calc.Line("Práca", Decimal("1"), "ks", Decimal("100"), Decimal("23"))],
                          refresh_snapshots=True)
    finally:
        db.release(token)
    send = Mock()
    monkeypatch.setattr(mailer, "send", send)
    backups.send_now(profile.path, date(2026, 12, 21))
    with ZipFile(io.BytesIO(send.call_args.kwargs["attachments"][0][1])) as archive:
        names = [name for name in archive.namelist() if name.startswith("faktury/")]
        assert names == [f"faktury/faktura_{number}.{extension}"
                         for number in ("FA-01", "fa-01_2", "2026002") for extension in ("pdf", "xml")]
        assert b"FA/01" in archive.read("faktury/faktura_FA-01.xml")
        assert b"fa-01" in archive.read("faktury/faktura_fa-01_2.xml")


def test_backup_email_escapes_names_and_works_without_invoices():
    text, html = backups._message("prva", "<b>Novák & syn</b>", "2026-12-21", False, [])
    assert "<b>Novák & syn</b>" in text
    assert "&lt;b&gt;Novák &amp; syn&lt;/b&gt;" in html and "<b>Novák" not in html
    assert "Počet faktúr: 0" in text and "Naposledy vystavená" not in text


def test_backup_now_reports_errors(monkeypatch):
    _company("prva", smtp_host="")
    _company("druha")
    _company("gmail", email_provider="gmail")
    send = Mock(side_effect=OSError("SMTP nedostupné"))
    monkeypatch.setattr(mailer, "send", send)
    client = FormClient(app)
    for slug in ("prva", "gmail"):
        response = client.post(f"/p/{slug}/nastavenia/zaloha")
        assert response.status_code == 400 and "e-mail nie je nastavený" in response.json()["detail"]
    send.assert_not_called()
    response = client.post("/p/druha/nastavenia/zaloha")
    assert response.status_code == 400 and response.json()["detail"] == "SMTP nedostupné"
    # A failed attempt does not replace the daily one.
    send.side_effect = None
    backups.check_due(date.today())
    assert send.call_count == 2
