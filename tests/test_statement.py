"""Import of a bank statement from a file. All statements here are made up."""

from datetime import date
from decimal import Decimal

import pytest

from app import bank_payments, banks, db, profiles, statement, version
from app.bank_payments import FILE
from app.banks import Movement
from app.main import app
from app.statement import StatementError, parse
from tests.web_client import FormClient

IBAN = "SK3112000000198742637541"
PAYER = "SK6911000000003968781519"
DAY = "2026-03-02"


@pytest.fixture(autouse=True)
def company(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(version, "CURRENT", version.Copy("1.0.0", False, "abc"))
    monkeypatch.setattr(statement, "_waiting", {})
    token = db.use(profiles.create("Firma", "firma").path)
    db.save_settings({"iban": "SK31 1200 0000 1987 4263 7541"})
    yield
    db.release(token)


@pytest.fixture
def client():
    return FormClient(app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 5000), follow_redirects=False)


def details(vs="20260001", text="Faktura", amount="", name="<Dbtr><Nm>Platiteľ</Nm></Dbtr>", account=PAYER):
    return (f"<TxDtls><Refs><EndToEndId>/VS{vs}/SS/KS0308</EndToEndId></Refs>{amount}<RltdPties>{name}"
            f"<DbtrAcct><Id><IBAN>{account}</IBAN></Id></DbtrAcct><Cdtr><Nm>Firma</Nm></Cdtr></RltdPties>"
            f"<RmtInf><Ustrd>{text}</Ustrd></RmtInf></TxDtls>")


def entry(amount="100.10", content=None, direction="CRDT", status="BOOK", ref="", day=f"<Dt>{DAY}</Dt>"):
    ref = f"<NtryRef>{ref}</NtryRef>" if ref else ""
    return (f'<Ntry>{ref}<Amt Ccy="EUR">{amount}</Amt><CdtDbtInd>{direction}</CdtDbtInd><Sts>{status}</Sts>'
            f"<BookgDt>{day}</BookgDt><NtryDtls>{details() if content is None else content}</NtryDtls></Ntry>")


def stmt(*entries, iban=IBAN, period="2026-03-01", until="2026-03-31"):
    return (f"<Stmt><Id>1</Id><FrToDt><FrDtTm>{period}T00:00:00</FrDtTm><ToDtTm>{until}T23:59:59</ToDtTm></FrToDt>"
            f"<Acct><Id><IBAN>{iban}</IBAN></Id></Acct>{''.join(entries)}</Stmt>")


def document(*statements, version="02", head=""):
    return (f'<?xml version="1.0" encoding="UTF-8"?>{head}<Document xmlns="{statement.NAMESPACE}{version}">'
            f"<BkToCstmrStmt>{''.join(statements)}</BkToCstmrStmt></Document>").encode()


def only(data):
    [account] = parse(data)
    [movement] = account.movements
    return movement


# ---------- reading ----------

def test_payment_of_the_slovak_standard():
    [account] = parse(document(stmt(entry())))
    assert (account.account, account.since, account.until) == (IBAN, "2026-03-01", "2026-03-31")
    assert account.movements == [Movement("", date(2026, 3, 2), Decimal("100.10"), "EUR", "Platiteľ", PAYER,
                                          "20260001", "Faktura")]


def test_outgoing_and_unbooked_entries():
    [account] = parse(document(stmt(entry("5", direction="DBIT"), entry(status="PDNG"))))
    assert [m.amount for m in account.movements] == [Decimal(-5)] and account.incoming == 0


def test_newer_version_of_the_message():
    data = document(stmt(entry(content=details(name="<Dbtr><Pty><Nm>Nový</Nm></Pty></Dbtr>"),
                               status="<Cd>BOOK</Cd>", day=f"<DtTm>{DAY}T23:30:00+01:00</DtTm>")), version="08")
    assert (only(data).counterparty_name, only(data).booked_on) == ("Nový", date(2026, 3, 2))


def test_name_may_be_at_the_account():
    data = document(stmt(entry(content=details(name="").replace("</Id></DbtrAcct>", "</Id><Nm>Účet</Nm></DbtrAcct>"))))
    assert only(data).counterparty_name == "Účet"


@pytest.mark.parametrize(("note", "message"), [
    ("Vklad", "Vklad"), ("&lt;NtryInf Ctg=&quot;X&quot;&gt;&lt;Nrtv&gt;Platba 1100/1&lt;/Nrtv&gt;&lt;/NtryInf&gt;", "")])
def test_note_of_the_bank_replaces_a_missing_message(note, message):
    content = details().replace("<RmtInf><Ustrd>Faktura</Ustrd></RmtInf>", "")
    data = stmt(entry(content=content).replace("</Ntry>", f"<AddtlNtryInf>{note}</AddtlNtryInf></Ntry>"))
    assert only(document(data)).message == message


@pytest.mark.parametrize(("end_to_end", "text", "expected"), [
    ("/VS123/SS/KS", "", "123"), ("/SS5/VS0012/KS", "", "0012"), ("/VS/SS/KS", "faktura VS: 77", "77"),
    ("NOTPROVIDED", "/VS55/SS/KS", "55"), ("NOTPROVIDED", "CVS123", ""), ("NOTPROVIDED", "VS12345678901", "")])
def test_variable_symbol(end_to_end, text, expected):
    content = details(text=text).replace("/VS20260001/SS/KS0308", end_to_end)
    assert only(document(stmt(entry(content=content)))).variable_symbol == expected


def test_domestic_account_of_the_payer():
    content = details().replace(f"<IBAN>{PAYER}</IBAN>", "<Othr><Id>123456</Id></Othr>").replace(
        "<RmtInf>", "<RltdAgts><DbtrAgt><FinInstnId><Othr><Id>0800</Id></Othr></FinInstnId></DbtrAgt></RltdAgts><RmtInf>")
    assert only(document(stmt(entry(content=content)))).counterparty_iban == "123456/0800"


def test_bulk_payment_is_split_only_when_it_adds_up():
    def item(vs, amount):
        return details(vs, amount=f'<AmtDtls><TxAmt><Amt Ccy="EUR">{amount}</Amt></TxAmt></AmtDtls>')

    [account] = parse(document(stmt(entry("30", item("1", 10) + item("2", 20)))))
    assert [(m.amount, m.variable_symbol) for m in account.movements] == [(10, "1"), (20, "2")]
    whole = only(document(stmt(entry("31", item("1", 10) + item("2", 20)))))
    assert (whole.amount, whole.variable_symbol) == (31, "") and "2" in whole.message
    assert only(document(stmt(entry("30", details() + details())))).amount == 30


def test_pages_of_one_account_are_joined():
    accounts = parse(document(stmt(entry(), until="2026-03-10"), stmt(entry(), period="2026-03-11"),
                              stmt(iban="SK00")))
    assert [(a.account, a.since, a.until, a.incoming) for a in accounts] == [
        (IBAN, "2026-03-01", "2026-03-31", 2), ("SK00", "2026-03-01", "2026-03-31", 0)]


@pytest.mark.parametrize(("data", "message"), [
    (b"", "Vyber"), (b"%PDF-1.7", "PDF"), (b"PK\x03\x04", "Rozbaľ"), ("dátum;suma".encode(), "camt.053"),
    (b"<html/>", "camt.053"), (document(stmt(entry()))[:-20], "neúplný"),
    (document(stmt(entry())).replace(b"camt.053", b"camt.054"), "camt.053"), (document(), "žiadny výpis"),
    (document(stmt(entry("NaN"))), "sumu"), (document(stmt(entry("-1"))), "sumu"), (document(stmt(entry("x"))), "sumu"),
    (document(stmt(entry("1E30"))), "sumu"),
    (document(stmt(entry(day="<Dt>2.3.2026</Dt>"))), "dátum"), (document(stmt(entry(day=""))), "dátum"),
    (document(stmt(entry(direction=""))), "príjem"), (document(stmt(iban="")), "číslo účtu")])
def test_unusable_file(data, message):
    with pytest.raises(StatementError, match=message):
        parse(data)


def test_size_limit(monkeypatch):
    monkeypatch.setattr(statement, "MAX_BYTES", 10)
    with pytest.raises(StatementError, match="väčší"):
        parse(b"x" * 11)


def test_entities_are_refused(tmp_path):
    secret = tmp_path / "tajne.txt"
    secret.write_text("heslo")
    for entity in (f'SYSTEM "{secret.as_uri()}"', '"text"'):
        with pytest.raises(StatementError, match="DOCTYPE"):
            parse(document(stmt(entry(content=details(text="&x;"))), head=f"<!DOCTYPE Document [<!ENTITY x {entity}>]>"))


# ---------- the same payment more than once ----------

def load(data):
    return sum(bank_payments.store(FILE, a.account, a.movements) for a in parse(data))


def test_overlapping_statements_do_not_repeat_payments():
    twins = entry(ref="1"), entry(ref="2")  # two equal payments of one day are two payments
    assert load(document(stmt(*twins))) == 2
    # another statement numbers its entries from the beginning
    assert load(document(stmt(entry("7", ref="1"), entry(ref="2"), entry(ref="3")))) == 1
    assert load(document(stmt(*twins, entry(ref="3")))) == 1
    assert len(bank_payments.list_all()) == 4


def api(bank_id, **changes):
    values = {"counterparty_name": "PLATITEL", "counterparty_iban": PAYER, "variable_symbol": "20260001"} | changes
    return Movement(bank_id, date.fromisoformat(DAY), Decimal("100.10"), "EUR", **values)


@pytest.mark.parametrize("changes", [{}, {"counterparty_iban": "3968781519/1100"}, {"counterparty_iban": ""},
                                     {"variable_symbol": "0020260001", "message": "iný text"}])
def test_payment_loaded_from_the_bank_and_from_a_file(changes):
    first, second = api("A1", **changes), api("A2", **changes)
    assert bank_payments.store("fio", IBAN, [first]) == 1
    assert load(document(stmt(entry()))) == 0
    assert load(document(stmt(entry(), entry()))) == 1  # the second one came later
    for _ in range(2):
        assert bank_payments.store("fio", IBAN, [first, second]) == 0
    assert bank_payments.store("fio", IBAN, [first, second, api("A3", **changes)]) == 1


def test_different_payers_are_different_payments():
    bank_payments.store("fio", IBAN, [api("A1", counterparty_iban="SK0000000000000000000001")])
    assert load(document(stmt(entry()))) == 1


# ---------- web ----------

def upload(client, data):
    return client.post("/p/firma/banka/vypis", files={"file": ("vypis.xml", data)}).headers["location"]


def test_upload_preview_and_save(client):
    assert "Nahrať výpis zo súboru" in client.get("/p/firma/banka").text
    url = upload(client, document(stmt(entry(), entry("5", direction="DBIT"))))
    page = client.get(url).text
    assert "SK31 1200" in page and "01.03.2026 – 31.03.2026" in page and "Uložiť nové platby (1)" in page
    assert "Skontroluj, či" not in page and not bank_payments.list_all()
    assert "msg" in client.post(url).headers["location"]
    [payment] = bank_payments.list_all()
    assert "Nahratý výpis" in client.get(f"/p/firma/banka/{payment.id}").text
    assert client.post(url).headers["location"].startswith("/p/firma/banka?err")
    page = client.get(upload(client, document(stmt(entry())))).text
    assert "žiadne nové" in page and "Uložiť nové platby" not in page


def test_warning_about_another_account(client):
    data = document(stmt(entry(), iban=PAYER))
    assert "nie je v nastaveniach firmy" in client.get(upload(client, data)).text
    db.save_settings({"iban": ""})
    assert "nemá v nastaveniach IBAN" in client.get(upload(client, data)).text
    banks._write("firma", banks.Connection("test", "x", {}, (banks.Account("1", PAYER),)))
    assert "Skontroluj, či" not in client.get(upload(client, data)).text


def test_upload_belongs_to_one_company(client):
    profiles.create("Druhá", "druha")
    url = upload(client, document(stmt(entry())))
    assert "err" in client.get(url.replace("/firma/", "/druha/")).headers["location"]


def test_file_errors_are_shown(client):
    assert "err" in upload(client, b"%PDF-1.7")
    assert "err" in client.post("/p/firma/banka/vypis").headers["location"]
