import json
import stat
import sys

import pytest
import requests
from lxml import html

from app import db, peppol, profiles, sapi, verteco
from app.main import app
from app.peppol import Status
from app.sapi import Access, Downloaded, PeppolError
from tests.web_client import FormClient

KEY = "0b7c1c52-0000-4000-8000-000000000001"
SECRET = "vpt_" + "a1" * 20
ACCESS = Access(KEY, SECRET, "0245:2120000001")
COMPANY = {"dic": "SK2120000001", "status": "active", "smpState": "registered"}


def answer(status=200, body=None, headers=None):
    r = requests.Response()
    r.status_code = status
    r._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    r.headers.update(headers or {})
    return r


class Postman:
    """Answers by the path; every request is kept."""

    def __init__(self):
        self.calls, self.tokens = [], 0
        self.answers = {"/api/v1/companies": answer(body=[COMPANY])}

    def __call__(self, method, url, **kwargs):
        assert url.startswith("https://") and kwargs["allow_redirects"] is False
        path = "/" + url.split("/", 3)[3]
        self.calls.append((method, url, kwargs))
        if path in self.answers:
            found = self.answers[path]
            found = found.pop(0) if isinstance(found, list) else found
            if isinstance(found, Exception):
                raise found
            return found
        if path == "/sapi/auth/token":
            self.tokens += 1
            return answer(body={"access_token": f"token-{self.tokens}", "expires_in": 3600})
        pytest.fail(f"unexpected {method} {url}")

    @property
    def last(self):
        return self.calls[-1][2]


@pytest.fixture(autouse=True)
def postman(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sapi, "_tokens", {})
    found = Postman()
    monkeypatch.setattr(sapi.requests, "request", found)
    token = db.use(profiles.create("Firma", "firma").path)
    db.save_settings({"company_dic": "2120000001"})
    yield found
    db.release(token)


@pytest.fixture
def client():
    return FormClient(app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 5000), follow_redirects=False)


def connect(connector="verteco", client_id=KEY, secret=SECRET):
    return peppol.connect("firma", connector, client_id, secret, db.get_settings())


# ---------- SAPI-SK ----------

def test_token_is_reused_and_renewed_after_refusal(postman):
    path = "/sapi/document/receive/1/acknowledge"
    postman.answers[path] = [answer(body={}), answer(body={}), answer(401, {}), answer(body={})]
    for _ in range(3):
        verteco.PRODUCTION.acknowledge(ACCESS, "1")
    assert postman.tokens == 2
    assert postman.last["headers"]["Authorization"] == "Bearer token-2"
    assert postman.last["headers"]["X-Peppol-Participant-Id"] == "0245:2120000001"


def test_send(postman):
    postman.answers["/sapi/document/send"] = answer(202, {
        "providerDocumentId": "x", "status": "ACCEPTED", "undeliverable": True, "warnings": ["w"]})
    sent = verteco.PRODUCTION.send(ACCESS, "<a>é</a>".encode(), document_id="7", receiver="0245:2020000002",
                                   idempotency_key="invoice-7")
    assert (sent.id, sent.accepted, sent.undeliverable, sent.warnings) == ("x", True, True, ("w",))
    assert postman.last["headers"]["Idempotency-Key"] == "invoice-7"
    body = postman.last["json"]
    assert body["payload"] == "<a>é</a>" and body["metadata"]["receiverParticipantId"] == "0245:2020000002"


def test_rejected_document_is_not_accepted(postman):
    postman.answers["/sapi/document/send"] = answer(202, {
        "providerDocumentId": "x", "status": "REJECTED", "detail": "BR-CO-15"})
    sent = verteco.PRODUCTION.send(ACCESS, b"<a/>", document_id="7", receiver="0245:1", idempotency_key="k")
    assert not sent.accepted and sent.detail == "BR-CO-15"


@pytest.mark.parametrize("failure", [requests.Timeout("token vpt_"), answer(504, b"error code: 504"),
                                     answer(429, {"error": "rate_limited"}, {"Retry-After": "37"})])
def test_unknown_result_is_retryable(postman, failure):
    postman.answers["/sapi/document/send"] = failure
    with pytest.raises(PeppolError) as e:
        verteco.PRODUCTION.send(ACCESS, b"<a/>", document_id="7", receiver="0245:1", idempotency_key="k")
    assert e.value.retryable and "vpt_" not in str(e.value)


def test_received_reads_all_pages(postman):
    def page(n, following=None):
        return answer(body={"documents": [{"documentId": n, "documentTypeId": "t", "senderParticipantId": "s",
                                           "creationDateTime": "2026-12-27T10:00:00Z"}], "nextPageToken": following})
    postman.answers["/sapi/document/receive"] = [page("a", "1"), page("b")]
    assert [d.id for d in verteco.PRODUCTION.received(ACCESS)] == ["a", "b"]
    assert (postman.last["params"]["pageToken"], postman.last["params"]["status"]) == ("1", "received")
    postman.answers["/sapi/document/receive"] = [page("a")]
    verteco.PRODUCTION.received(ACCESS, everything=True)
    assert "status" not in postman.last["params"]


def test_download_keeps_the_document(postman):
    postman.answers["/sapi/document/receive/a%2Fb"] = answer(body={"payload": "<Invoice>č</Invoice>"})
    assert verteco.PRODUCTION.download(ACCESS, "a/b") == Downloaded("<Invoice>č</Invoice>".encode())


@pytest.mark.parametrize("retention, expected", [
    ({"mode": "secure", "contentAvailableUntil": "2027-01-10T10:00:00Z"}, "2027-01-10T10:00:00Z"),
    ({"mode": "secure", "contentAvailableUntil": None}, ""), ({"mode": "storage", "contentAvailableUntil": None}, ""), (None, ""),
])
def test_download_knows_when_the_content_is_wiped(postman, retention, expected):
    postman.answers["/sapi/document/receive/a"] = answer(body={"payload": "<a/>", "metadata": {"retention": retention}})
    assert verteco.PRODUCTION.download(ACCESS, "a").available_until == expected


def test_check(postman):
    postman.answers["/sapi/document/validate"] = answer(body={"valid": False, "errors": ["BR-1"], "warnings": ["w"]})
    assert verteco.PRODUCTION.check(ACCESS, b"<a/>") == (("BR-1",), ("w",))


# ---------- state of the company ----------

@pytest.mark.parametrize("companies, expected", [
    ([], Status("missing")),
    ([COMPANY | {"dic": "2020000002"}], Status("missing")),
    ([COMPANY | {"status": "pending_verification", "smpState": None}], Status("unverified")),
    ([COMPANY], Status("active")),
    ([COMPANY | {"smpState": None}], Status("active")),
    ([COMPANY | {"smpState": "elsewhere", "smpHolder": "Iný poštár"}], Status("elsewhere", "Iný poštár")),
    ([COMPANY | {"smpState": "external"}], Status("sending")),
    ([COMPANY | {"smpState": "new-one"}], Status("unknown")),
])
def test_status(postman, companies, expected):
    postman.answers["/api/v1/companies"] = answer(body=companies)
    assert verteco.PRODUCTION.status(ACCESS) == expected


def test_key_only_for_sending_is_explained(postman):
    postman.answers["/api/v1/companies"] = answer(403, {"error": "token_not_allowed"})
    with pytest.raises(PeppolError, match="len na odosielanie"):
        connect()
    assert peppol.connection("firma") is None


# ---------- connection ----------

def test_company_without_postman_can_be_connected_and_checked_later(postman):
    postman.answers["/api/v1/companies"] = [answer(body=[]), answer(body=[COMPANY])]
    assert connect().state == "missing"
    assert peppol.refresh("firma", db.get_settings()).state == "active"
    assert peppol.connection("firma").state == "active"


def test_access_is_stored_outside_the_company(tmp_path):
    connect()
    path = tmp_path / "peppol" / "firma.json"
    assert SECRET in path.read_text() and SECRET.encode() not in profiles.export_bytes("firma")
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert SECRET not in repr(peppol.connection("firma")) + repr(ACCESS)


def test_saved_secret_is_used_only_for_the_same_key_and_environment(postman):
    connect()
    connect(secret="")
    for changed in ({"connector": "verteco-test"}, {"client_id": KEY[:-1] + "2"}):
        with pytest.raises(PeppolError, match="Zadaj Client ID"):
            connect(secret="", **changed)


def test_test_environment_has_its_own_address(postman):
    connect("verteco-test")
    assert {c[1].split("/")[2] for c in postman.calls} == {"test.peppol.verteco.digital"}


@pytest.mark.parametrize("settings", [{"company_dic": ""}, {"company_dic": "12345678"}, {"company_country": "CZ"}])
def test_dic_is_required(postman, settings):
    db.save_settings(settings)
    with pytest.raises(PeppolError, match="DIČ"):
        connect()
    assert not postman.calls


def test_wrong_credentials_keep_the_previous_connection(postman):
    before = connect()
    postman.answers["/sapi/auth/token"] = answer(401, {"error": {"code": "SAPI-AUTH-001", "message": "x"}})
    with pytest.raises(PeppolError, match="neprijal prístupové údaje"):
        connect(secret="vpt_other")
    assert peppol.connection("firma") == before


def test_changed_dic_needs_a_new_connection():
    connect()
    db.save_settings({"company_dic": "2020000002"})
    with pytest.raises(PeppolError, match="zmenilo"):
        peppol.refresh("firma", db.get_settings())


# ---------- settings ----------

def test_settings_flow(client, postman):
    url = "/p/firma/nastavenia"
    assert "Elektronické faktúry sa zatiaľ nedajú posielať" in client.get(url).text
    r = client.post(url + "/peppol/pripojit", data={"connector": "verteco", "client_id": KEY, "client_secret": SECRET,
                                                    "company_dic": "2120000001", "company_name": "Nová"})
    assert r.status_code == 303 and "err=" not in r.headers["location"]
    assert db.get_settings()["company_name"] == "Nová"  # unsaved settings are not lost
    page = client.get(url).text
    assert "Firma je pripojená" in page and SECRET not in page
    postman.answers["/api/v1/companies"] = answer(body=[COMPANY | {"smpState": "elsewhere", "smpHolder": "Iný"}])
    client.post(url + "/peppol/stav")
    page = client.get(url).text
    assert "Príjem má iný poštár" in page and "Teraz ho má: Iný" in page
    client.post(url + "/peppol/odpojit")
    assert peppol.connection("firma") is None


def test_error_is_shown_in_the_open_part(client):
    r = client.post("/p/firma/nastavenia/peppol/pripojit", data={"connector": "verteco", "client_id": "a@b.sk",
                                                                 "client_secret": "x"})
    page = client.get(r.headers["location"]).text
    assert "nie e-mail" in page and '<details class="setting" id="peppol" open' in page


def test_access_data_only_over_local_address(postman):
    remote = FormClient(app, client=("192.168.1.5", 5000), follow_redirects=False)
    r = remote.post("/p/firma/nastavenia/peppol/pripojit", data={"connector": "verteco", "client_id": KEY,
                                                                 "client_secret": SECRET})
    assert "err=" in r.headers["location"] and not postman.calls


def test_each_environment_has_its_own_guide(client):
    page = html.fromstring(client.get("/p/firma/nastavenia").text)
    for connector in (verteco.PRODUCTION, verteco.TEST):
        [guide] = page.xpath(f"//details[@data-peppol-guide='{connector.id}']")
        links = [(a.get("href"), a.text_content()) for a in guide.iter("a")]
        assert all(url == "https://" + text for url, text in links)  # the whole address is visible
        own = [url for url, _ in links if "verteco.digital" in url]
        assert own and all(url.startswith(connector.base + "/") for url in own)
        assert ("hidden" in guide.attrib) == connector.test
        assert ("testovacie konto" in guide.text_content()) == connector.test
