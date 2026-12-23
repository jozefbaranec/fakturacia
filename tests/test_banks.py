import json
import re
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest

from app import bank_payments, banks, db, invoices, profiles, tatrabanka, version
from app.banks import Access, Account, BankError, ConsentExpired, Movement
from app.calc import Line
from app.main import app
from tests.web_client import FormClient

TODAY = date.today()
SOON = (TODAY + timedelta(days=100)).isoformat()


@pytest.fixture(autouse=True)
def company(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(version, "CURRENT", version.Copy("1.0.0", False, "abc"))
    monkeypatch.setattr(banks, "_pending", {})
    monkeypatch.setattr(tatrabanka.requests, "request", lambda *a, **k: pytest.fail("network"))
    token = db.use(profiles.create("Firma", "firma").path)
    db.save_settings({"iban": "SK31 1200 0000 1987 4263 7541", "company_ico": "12345678"})
    with db.tx() as c:
        c.execute("INSERT INTO partners (name) VALUES ('Odberateľ')")
    yield
    db.release(token)


@pytest.fixture
def client():
    return FormClient(app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 5000), follow_redirects=False)


def invoice(number="20260001", price="100", vs=None, currency="EUR"):
    header = {"number": number, "partner_id": "1", "issue_date": TODAY.isoformat(),
              "delivery_date": TODAY.isoformat(), "due_date": TODAY.isoformat(),
              "variable_symbol": number if vs is None else vs, "constant_symbol": "", "buyer_reference": "",
              "order_reference": "", "currency": currency, "note": "", "footer_note": ""}
    return invoices.save(None, header, [Line("Práca", Decimal(1), "ks", Decimal(price), Decimal(0))], True)


def received(amount="100", vs="20260001", currency="EUR", message="", bank_id="1"):
    bank_payments.store("test", "SK1", [Movement(bank_id, TODAY, Decimal(amount), currency, "Platiteľ",
                                                 variable_symbol=vs, message=message)])
    return next(p for p in bank_payments.list_all())


def suggestions(payment):
    return bank_payments.suggest(payment, invoices.list_all())


# ---------- storage ----------

def test_only_new_incoming_payments_are_stored():
    moves = [Movement("a", TODAY, Decimal(5), "EUR"), Movement("b", TODAY, Decimal(-5), "EUR")]
    assert bank_payments.store("test", "SK1", moves) == 1
    assert bank_payments.store("test", "SK1", moves) == 0
    assert bank_payments.store("test", "SK2", moves) == 1  # another account may use the same identifiers
    assert len(bank_payments.list_all()) == 2


def test_movements_without_identifier_get_a_stable_one():
    twin = Movement("", TODAY, Decimal(5), "EUR")
    first = banks.with_ids([twin, twin])
    assert first[0].bank_id != first[1].bank_id
    assert banks.with_ids([Movement("x", TODAY, Decimal(1), "EUR"), twin, twin])[1:] == first


# ---------- suggestions ----------

def test_symbol_currency_and_balance():
    a = invoice()
    invoice("20260002", currency="USD", vs="20260001")
    [s] = suggestions(received(vs="0020260001"))
    assert (s.invoice.id, s.reason, s.amount, s.certain) == (a, "vs", 100, True)


def test_symbol_in_message():
    invoice()
    [s] = suggestions(received(vs="", message="faktura 20260001 dakujeme"))
    assert s.reason == "message" and s.certain


def test_missing_symbol_falls_back_to_amount_without_certainty():
    invoice()
    invoice("20260002")
    invoice("20260003", price="55")
    found = suggestions(received(vs=""))
    assert len(found) == 2 and not any(s.certain for s in found)


def test_empty_symbols_do_not_match():
    invoice(vs="")
    assert suggestions(received("70", vs="0000")) == []


# ---------- assignment ----------

def test_partial_payment():
    inv, p = invoice(), received("40")
    bank_payments.assign(p.id, inv, "40")
    assert invoices.load(inv).outstanding == 60
    assert bank_payments.get(p.id).state == "done"
    with pytest.raises(ValueError, match="celá priradená"):
        bank_payments.assign(p.id, inv, "40")


def test_overpayment_can_cover_another_invoice_or_be_put_aside():
    first, second, p = invoice(), invoice("20260002", "30"), received("150")
    with pytest.raises(ValueError, match="zostatok"):
        bank_payments.assign(p.id, first, "150")
    bank_payments.assign(p.id, first, "100")
    assert bank_payments.get(p.id).remaining == 50
    bank_payments.assign(p.id, second, "30")
    bank_payments.set_ignored(p.id, True)
    assert (bank_payments.get(p.id).remaining, bank_payments.get(p.id).state) == (20, "ignored")
    third = invoice("20260003")
    with pytest.raises(ValueError, match="nepriradenú"):
        bank_payments.assign(p.id, third, "21")


def test_other_currency_is_refused():
    inv, p = invoice(currency="USD"), received()
    with pytest.raises(ValueError, match="Mena"):
        bank_payments.assign(p.id, inv, "100")


def test_unassign_removes_the_payment():
    inv, p = invoice(), received()
    bank_payments.assign(p.id, inv, "100")
    [paid] = invoices.load(inv).payments
    with pytest.raises(ValueError, match="bankovým"):
        invoices.save_payment(inv, "1", TODAY.isoformat(), paid.id)
    bank_payments.unassign(p.id, paid.id)
    assert not invoices.load(inv).payments and bank_payments.get(p.id).state == "open"


def test_deleting_the_invoice_frees_the_payment():
    inv, p = invoice(), received()
    bank_payments.assign(p.id, inv, "100")
    invoices.delete(inv)
    assert bank_payments.get(p.id).remaining == 100


@pytest.mark.parametrize("bank_amount", ["100", "110"])
def test_payment_entered_by_hand_is_linked_not_repeated(bank_amount):
    inv = invoice()
    invoices.settle(inv, TODAY.isoformat())
    p = received(bank_amount)
    [s] = suggestions(p)
    assert s.manual and not s.certain
    with pytest.raises(bank_payments.DuplicatePayment):
        bank_payments.assign(p.id, inv, "100")
    bank_payments.link(p.id, inv, s.manual.id)
    assert invoices.load(inv).paid_amount == 100
    bank_payments.unassign(p.id, s.manual.id)
    [kept] = invoices.load(inv).payments  # the user's own record survives
    assert kept.bank_transaction_id is None


def test_equal_instalment_can_be_confirmed():
    inv = invoice()
    invoices.save_payment(inv, "50", TODAY.isoformat())
    p = received("50")
    with pytest.raises(bank_payments.DuplicatePayment):
        bank_payments.assign(p.id, inv, "50")
    bank_payments.assign(p.id, inv, "50", duplicate_ok=True)
    assert invoices.load(inv).is_paid


# ---------- connection and web ----------

def test_test_connectors_are_not_in_a_release(monkeypatch):
    assert set(banks.connectors()) == {"tatrabanka", "tatrabanka-sandbox", "test"}
    monkeypatch.setattr(version, "CURRENT", version.Copy("1.0.0", True, "abc"))
    assert set(banks.connectors()) == {"tatrabanka"}


def test_whole_flow_with_the_test_bank(client, tmp_path):
    ids = [invoice(f"2026000{n}", str(n * 100)) for n in range(1, 5)]
    assert "Banka nie je pripojená" in client.get("/p/firma/banka").text
    assert client.post("/p/firma/nastavenia/banka/test/pripojit").headers["location"].startswith("/p/firma/banka?msg")
    for expected in ("5", None):
        location = client.post("/p/firma/banka/nacitat").headers["location"]
        assert location.endswith("5") if expected else "err" not in location
    assert len(bank_payments.list_all()) == 5
    page = client.get("/p/firma/banka").text
    assert page.count("Potvrdiť") == 3 and "preplatok" in page and "čiastočná úhrada" in page and "iba podľa sumy" in page
    p = next(p for p in bank_payments.list_all() if p.variable_symbol == "20260001")
    assert client.post(f"/p/firma/banka/{p.id}/priradit", data={"invoice_id": ids[0], "amount": "100.00"}
                       ).headers["location"].startswith("/p/firma/banka?msg")
    assert invoices.load(ids[0]).is_paid
    assert "platba z banky" in client.get(f"/p/firma/faktury/{ids[0]}").text
    for state in ("done", "ignored", ""):
        assert client.get(f"/p/firma/banka?stav={state}").status_code == 200
    assert client.get(f"/p/firma/banka/{p.id}").status_code == 200
    assert b"connected_at" not in profiles.export_bytes("firma")
    client.post("/p/firma/nastavenia/banka/test/odpojit")
    assert not banks.connections("firma") and len(bank_payments.list_all()) == 5


def test_duplicate_found_after_choosing_an_invoice(client):
    inv = invoice(vs="7")
    invoices.save_payment(inv, "50", TODAY.isoformat())
    p = received("50", vs="")
    location = client.post(f"/p/firma/banka/{p.id}/priradit", data={"invoice_id": inv, "amount": "50"}).headers["location"]
    assert f"faktura={inv}" in location
    assert "Prepojiť s ručnou úhradou" in client.get(location).text


def test_sync_continues_from_the_last_load_and_renews_consent(monkeypatch):
    asked = []
    connector = banks.connectors()["test"]
    monkeypatch.setattr(connector, "movements", lambda access, account, since: asked.append(since) or [])
    banks.start("firma", "test", {}, "")
    banks.sync("firma", "test")
    banks.sync("firma", "test")
    assert asked == [TODAY - timedelta(days=90), TODAY - timedelta(days=7)]
    old = [Account("1", "SK1", consent_until="2020-01-01")]
    monkeypatch.setattr(connector, "accounts", lambda access: old)
    with pytest.raises(ConsentExpired):
        banks.sync("firma", "test")
    assert banks.connection("firma", "test").needs_consent


def test_load_with_a_gap_does_not_move_the_start(monkeypatch):
    monkeypatch.setattr(banks.connectors()["test"], "movements", lambda *a: [])
    banks.start("firma", "test", {}, "")
    banks.sync("firma", "test")
    saved = banks.connection("firma", "test")
    past = (TODAY - timedelta(days=30)).isoformat()
    banks._update("firma", saved, synced=dict.fromkeys(saved.synced, past))
    banks.sync("firma", "test", TODAY - timedelta(days=1))
    assert set(banks.connection("firma", "test").synced.values()) == {past}
    banks.sync("firma", "test")
    assert set(banks.connection("firma", "test").synced.values()) == {TODAY.isoformat()}


@pytest.mark.parametrize("dev", [True, False])
def test_every_bank_with_access_data_has_a_guide(client, monkeypatch, dev):
    monkeypatch.setattr(version, "CURRENT", version.Copy("1.0.0", not dev, "abc"))
    assert version.CURRENT.is_dev == dev
    page = client.get("/p/firma/nastavenia").text
    offered = [c for c in banks.connectors().values() if c.needs_client]
    assert offered and all(c.guide for c in offered)
    for c in offered:
        assert f'data-copy="http://127.0.0.1:8766/p/firma/nastavenia/banka/{c.id}/callback"' in page
    assert page.count("Premium Production Plan") == 1  # not in the guide for the sandbox


def test_error_keeps_the_bank_open(client):
    location = client.post("/p/firma/nastavenia/banka/tatrabanka-sandbox/pripojit").headers["location"]
    assert location.endswith("#banka")
    page = client.get(location).text
    [details] = re.findall(r'<details[^>]*data-connection="Tatra banka"[^>]*>', page)
    assert "open" in details and 'value="tatrabanka-sandbox" checked' in page
    assert page.count("Zadaj Client ID aj Client secret") == 2  # at the top and next to the form


def test_one_section_for_a_bank_and_no_switch_in_a_release(client, monkeypatch):
    page = client.get("/p/firma/nastavenia").text
    assert page.count('data-connection="Tatra banka"') == 1 and "Testovacie prostredie" in page
    monkeypatch.setattr(version, "CURRENT", version.Copy("1.0.0", True, "abc"))
    page = client.get("/p/firma/nastavenia").text
    assert page.count("data-connection=") == 1 and "bank-environments" not in page
    assert "Testovacia banka" not in page


@pytest.mark.parametrize("stored, listed", [
    ("Tatra banka", "Tatra banka"), ("tatra banka, a.s.", "Tatra banka"), ("Tatra banka a. s.", "Tatra banka"),
    ("Moja banka", ""), ("", "")])
def test_bank_entered_earlier_is_recognized_and_kept(client, stored, listed):
    db.save_settings({"bank_name": stored})
    assert banks.listed(stored) == listed
    page = client.get("/p/firma/nastavenia").text
    assert f'name="bank_name" value="{stored}"' in page
    if listed:
        assert f'value="{stored}" data-bank="{listed}" selected' in page
    else:
        assert ('data-other selected' in page) == bool(stored)


def test_connecting_saves_the_settings_sent_along(client):
    form = {"client_id": "id", "client_secret": "tajne", "bank_name": "Tatra banka", "default_due_days": "x"}
    url = "/p/firma/nastavenia/banka/tatrabanka/pripojit"
    assert client.post(url, data=form).status_code == 200 and not banks.authorization_pending()
    assert db.get_settings()["bank_name"] == ""
    response = client.post(url, data=form | {"default_due_days": "21"})
    assert response.headers["location"].startswith("https://api.tatrabanka.sk/")
    settings = db.get_settings()
    assert (settings["bank_name"], settings["default_due_days"]) == ("Tatra banka", "21")
    assert "tajne" not in settings.values()


# ---------- Tatra banka ----------

class Response:
    def __init__(self, body, status=200):
        self.content, self.status_code = json.dumps(body).encode(), status

    def json(self, **kwargs):
        return json.loads(self.content, **kwargs)


ACCOUNTS = {"accounts": [{"accountId": "acc/1", "bankCode": "TBSK", "status": "enabled", "displayName": "Firma",
                          "consentExpirationDate": f"{SOON}T10:00:00+02:00",
                          "accountReference": {"iban": "SK6911000000003968781519", "currency": "EUR"}}]}
INCOMING = {"transactionId": "T1", "transactionState": "BOOKED", "endToEndId": "/VS20260001/SS/KS",
            "bookingDate": TODAY.isoformat(), "transactionAmount": {"amount": 100.10, "currency": "EUR"},
            "debtorName": "Platiteľ", "debtorAccount": {"iban": "SK22"}, "creditorName": "Firma",
            "remittanceInformationUnstructured": "Správa"}


@pytest.fixture
def bank(monkeypatch):
    """Answers requests in order and records them."""
    calls, answers = [], []

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return answers.pop(0)

    monkeypatch.setattr(tatrabanka.requests, "request", request)
    return calls, answers


def test_tatra_banka_connects_and_loads(client, bank):
    calls, answers = bank
    base = "/p/firma/nastavenia/banka/tatrabanka-sandbox"
    page = client.get("/p/firma/nastavenia").text
    assert f"http://127.0.0.1:8766{base}/callback" in page
    response = client.post(base + "/pripojit", data={"client_id": "id", "client_secret": "tajne"})
    url = urlsplit(response.headers["location"])
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc + url.path == "api.tatrabanka.sk/premium/sandbox/auth/oauth/v2/authorize"
    assert query["scope"] == "PREMIUM_AIS" and query["code_challenge_method"] == "S256" and "tajne" not in url.query
    assert banks.authorization_pending()

    answers += [Response({"access_token": "A", "refresh_token": "R"}), Response(ACCOUNTS)]
    assert "err" in client.get(f"{base}/callback", params={"state": "iny", "code": "kod"}).headers["location"]
    assert not calls
    location = client.get(f"{base}/callback", params={"state": query["state"], "code": "kod"}).headers["location"]
    assert location.startswith("/p/firma/banka?msg")
    assert calls[0][2]["auth"] == ("id", "tajne") and calls[0][2]["data"]["redirect_uri"] == query["redirect_uri"]
    assert not banks.authorization_pending()
    page = client.get("/p/firma/nastavenia").text
    assert "tajne" not in page and "SK69 1100" in page

    answers += [Response(ACCOUNTS), Response({"transactions": [INCOMING, INCOMING | {
        "transactionId": "T2", "transactionAmount": {"amount": -5, "currency": "EUR"}}]})]
    client.post("/p/firma/banka/nacitat")
    [p] = bank_payments.list_all()
    assert (p.amount, p.variable_symbol, p.counterparty_name) == (Decimal("100.10"), "20260001", "Platiteľ")
    assert "/v5/accounts/acc%2F1/transactions" in calls[-1][1]


def access(**kwargs):
    return Access({"client_id": "id", "client_secret": "s", "access_token": "A", "refresh_token": "R"}, **kwargs)


ACCOUNT = Account("1", "SK1", bank_code="TBSK")


def test_paging_never_leaves_the_bank(bank):
    calls, answers = bank
    link = {"next": {"href": "https://evil.example/v4/x?entryReferenceFrom=abc&&dateFrom=2021-10-19"}}
    answers += [Response({"transactions": [INCOMING], "_links": link}), Response({"transactions": [INCOMING]})]
    assert len(tatrabanka.PRODUCTION.movements(access(), ACCOUNT, TODAY)) == 2
    assert calls[1][1].startswith("https://api.tatrabanka.sk/premium/production/v5/")
    assert calls[1][2]["params"]["entryReferenceFrom"] == "abc"
    assert calls[1][2]["params"]["dateFrom"] == TODAY.isoformat()


def test_repeated_page_is_an_error(bank):
    page = {"transactions": [], "_links": {"next": {"href": "https://x/?page=2"}}}
    bank[1].extend([Response(page), Response(page)])
    with pytest.raises(BankError, match="úplný"):
        tatrabanka.PRODUCTION.movements(access(), ACCOUNT, TODAY)


def test_expired_token_is_renewed_and_kept(bank):
    kept = []
    bank[1].extend([Response({}, 401), Response({"access_token": "B", "refresh_token": "R2"}), Response(ACCOUNTS)])
    tatrabanka.PRODUCTION.accounts(access(on_renew=kept.append))
    assert (kept[0]["access_token"], kept[0]["refresh_token"], kept[0]["client_id"]) == ("B", "R2", "id")


@pytest.mark.parametrize(("answers", "error"), [
    ([Response({}, 401), Response({"error": "invalid_grant"}, 400)], ConsentExpired),
    ([Response({}, 401), Response({"access_token": "B"}), Response({}, 401)], ConsentExpired),
    ([Response({}, 429)], BankError), ([Response([])], BankError), ([Response({"accounts": [{}]})], BankError),
])
def test_bank_errors(bank, answers, error):
    bank[1].extend(answers)
    with pytest.raises(error) as caught:
        tatrabanka.PRODUCTION.accounts(access())
    assert caught.type is error


def test_disconnect_during_a_load_does_not_restore_the_access(monkeypatch):
    connector = banks.connectors()["test"]
    banks.start("firma", "test", {}, "")
    monkeypatch.setattr(connector, "movements", lambda *a: banks.disconnect("firma", "test") or [])
    banks.sync("firma", "test")
    assert not banks.connections("firma")


def test_access_is_readable_only_by_the_owner(tmp_path):
    banks.start("firma", "test", {}, "")
    path = tmp_path / "bank" / "firma" / "test.json"
    assert path.stat().st_mode & 0o077 == 0
