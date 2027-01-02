import io
import json
import os
import subprocess
from decimal import Decimal as D

import anthropic
import httpx2
import pytest
import segno
from lxml import html
from PIL import Image
from starlette.datastructures import FormData

from app import ai, db, exchange_rates, receipts, scanner, travel
from app.main import app
from tests.test_travel import by_car, car, firm, form, jana, peter  # noqa: F401 (fixtures)
from tests.web_client import FormClient

CODE = "O-7DBCDA8A56EE426DBCDA8A56EE426D1A"
OTHER = "O-0123456789ABCDEF0123456789ABCDEF"


def found(**values):
    return {key: None for key in receipts._PROPERTIES} | {
        "kind": "parking_or_toll", "merchant": "Parkovisko Test", "city": "Žilina", "issued_on": "2026-12-10", "issued_at": "10:30",
        "total": "4.50", "currency": "EUR", "unsure": []} | values


FUEL = {"kind": "fuel", "merchant": "Pumpa Test", "fuel": "petrol", "fuel_quantity": "40.12", "fuel_unit_price": "1.40", "total": "56.17"}


class FakeAI:
    def __init__(self, *documents, error=""):
        self.documents, self.error = documents, error

    def ask(self, instructions, mime, data, schema):
        if self.error:
            raise ai.AIError(self.error)
        return {"documents": list(self.documents)}


def photo(*codes, color="white"):
    image = Image.new("RGB", (900, 500 * max(1, len(codes))), color)
    for n, code in enumerate(codes):
        out = io.BytesIO()
        segno.make(code).save(out, kind="png", scale=6)
        image.paste(Image.open(out).convert("RGB"), (100, 500 * n + 60))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def add(*documents, data=b"%PDF-1", payer="company", **values):
    [receipt_id], problems = receipts.upload([("blocek.pdf", data)], str(payer))
    assert problems == []
    return receipts.read(FakeAI(*(documents or [found(**values)])), receipt_id)


def confirm(receipt, **changes):
    values = receipt.form | changes
    return receipts.assign(receipt.row["id"], FormData(
        [(k, v) for k, v in values.items() if k != "refuel_trips"] + [("refuel_trips", i) for i in values["refuel_trips"]]))


# ---------- reading ----------

def test_receipt_gets_to_the_proposed_trip(jana, peter):
    trip = travel.save(None, form(jana))
    travel.save(None, form(peter))  # the payer is not there
    add(payer=jana)
    [r] = receipts.waiting()
    assert r.best.trip.id == trip and r.best.reasons == ["dátum", "miesto", "čas"] and r.notes == []
    assert "Žilina" in confirm(r)
    [d] = travel.load(trip).documents
    assert (d["kind"], d["amount"], d["person_id"], d["note"], d["filename"]) == (
        "parking", "4.50", jana, "Parkovisko Test, Žilina", "blocek.pdf")
    assert receipts.count() == 0 and travel.document_file(trip, d["id"])["data"] == b"%PDF-1"
    with pytest.raises(ValueError, match="už priradený"):
        confirm(r)


def test_two_equal_trips_are_left_to_the_user(jana):
    for _ in range(2):
        travel.save(None, form(jana))
    add(payer=jana)
    [r] = receipts.waiting()
    assert r.best is None and r.form["trip_id"] == "" and len(r.fits) == 2
    with pytest.raises(ValueError, match="Vyber cestu"):
        confirm(r)


def test_ticket_is_matched_by_the_day_of_travel(jana):
    travel.save(None, form(jana, starts_at="2026-11-02T08:00", ends_at="2026-11-02T16:00"))
    trip = travel.save(None, form(jana, destination="Košice"))
    add(kind="transport_ticket", issued_on="2026-11-02", travel_on="2026-12-10", travel_to="Kosice", city=None)
    [r] = receipts.waiting()
    assert r.best.trip.id == trip and r.best.reasons == ["deň cesty", "miesto"]


def test_closed_month_is_not_offered(jana):
    travel.save(None, form(jana, starts_at="2026-11-10T08:00", ends_at="2026-11-10T16:00"))
    travel.close("2026-11")
    add(issued_on="2026-11-10")
    assert receipts.waiting()[0].fits == []


def test_more_receipts_in_one_file(jana):
    travel.save(None, form(jana))
    data = photo(CODE, OTHER)
    ids = add(found(uid=OTHER.replace("89", "B9"), total="1"), found(uid=CODE, total="2"), found(total="3"), data=data)
    parts = receipts.waiting(ids)
    assert [(r.form["amount"], r.found["qr"]) for r in parts] == [("1.00", OTHER), ("2.00", CODE), ("3.00", "")]
    for r in parts:
        confirm(r)
    [trip] = travel.in_month("2026-12")
    assert len(trip.documents) == 3 and trip.warnings == []  # the same file, but different receipts
    assert receipts.upload([("x.png", data)], "company") == ([], ["x.png: tento súbor je už nahratý."])


def test_split_file_is_not_split_again(jana):
    first, _ = add(found(), found())
    with pytest.raises(ValueError, match="už rozdelený"):
        receipts.read(FakeAI(found()), first)


def test_same_receipt_photographed_twice(jana):
    travel.save(None, form(jana))
    add(data=photo(CODE))
    assert receipts.waiting()[0].notes == []
    confirm(receipts.waiting()[0])
    [second], _ = receipts.upload([("znova.png", photo(CODE, color="ivory"))], "company")
    assert "rovnaký QR kód" in receipts.waiting([second])[0].notes[0]  # known even without AI
    receipts.read(FakeAI(found()), second)
    confirm(receipts.waiting()[0])
    assert "viackrát" in travel.in_month("2026-12")[0].warnings[0]


def test_camera_does_not_read_the_same_receipt_again(jana):
    [first], _ = receipts.upload([("a.png", photo(CODE))], "company", captured=True)
    again = [("b.png", photo(CODE, color="lightgrey"))]
    ids, problems = receipts.upload(again, "company", captured=True)
    assert ids == [] and "už odfotený" in problems[0]
    receipts.read(FakeAI(), first)  # not readable, so another photo is welcome
    assert receipts.upload(again, "company", captured=True)[0]
    assert receipts.upload([("c.png", photo(CODE, OTHER))], "company", captured=True)[0]


def test_only_the_receipt_is_kept(jana):
    """A red background with two receipts; each is stored alone and the rest of the photo is gone."""
    trip = travel.save(None, form(jana))
    image = Image.new("RGB", (1000, 800), "red")
    image.paste("white", (100, 100, 400, 700))
    image.paste("white", (600, 200, 900, 600))
    out = io.BytesIO()
    image.save(out, "PNG")
    add(found(box=[100, 100, 400, 700]), found(box=[600, 200, 900, 600], total="1.00"), data=out.getvalue())
    first, second = receipts.waiting()
    whole = Image.open(io.BytesIO(receipts.file(second.row["id"], whole=True)["data"]))
    assert whole.size == (1000, 800)
    confirm(first)
    stored = travel.document_file(trip, travel.load(trip).documents[0]["id"])["data"]
    assert Image.open(io.BytesIO(stored)).size == (324, 624)  # with a small margin
    receipts.set_crop(second.row["id"], "600,200,900,600")
    assert Image.open(io.BytesIO(receipts.file(second.row["id"])["data"])).size == (300, 400)
    for wrong in ("1,2,3", "a,b,c,d", "10,10,20,20", "900,600,600,200"):
        with pytest.raises(ValueError, match="väčšiu"):
            receipts.set_crop(second.row["id"], wrong)
    receipts.set_crop(second.row["id"], "")
    assert receipts.file(second.row["id"])["data"] == receipts.file(second.row["id"], whole=True)["data"]


def test_photo_split_by_hand(jana):
    """Each receipt has its own part, code and hash, and AI sees only that part."""
    trip = travel.save(None, form(jana))
    [first], _ = receipts.upload([("sken.png", photo(CODE, OTHER))], str(jana))
    second = receipts.add_part(first, "0,500,900,1000")
    assert [r.notes for r in receipts.waiting()] == [[], []]
    with pytest.raises(ValueError, match="Najprv cez Orezať"):
        receipts.read(FakeAI(found()), first)
    receipts.set_crop(first, "0,0,900,500")

    class Seen(FakeAI):
        def ask(self, instructions, mime, data, schema):
            assert Image.open(io.BytesIO(data)).size == (900, 500)
            return super().ask(instructions, mime, data, schema)
    assert receipts.read(Seen(found(box=[100, 100, 300, 300])), first) == [first]
    receipts.read(Seen(found(total="1.00")), second)
    a, b = receipts.waiting()
    assert (a.found["qr"], b.found["qr"]) == (CODE, OTHER) and (a.row["crop"], b.row["crop"]) == ("0,0,900,500", "0,500,900,1000")
    assert a.row["person_id"] == b.row["person_id"] == jana and b.row["filename"].startswith("sken (2).")
    confirm(b)
    third = receipts.add_part(first, "0,0,400,400")
    assert receipts.waiting([third])[0].row["filename"].startswith("sken (3).")  # not the number of the confirmed one
    assert receipts.waiting([receipts.add_part(third, "0,0,300,300")])[0].row["filename"].startswith("sken (4).")
    confirm(receipts.waiting([first])[0])
    assert len(travel.load(trip).documents) == 2 and travel.load(trip).warnings == []


def test_part_marked_by_hand_is_one_receipt(jana):
    [first], _ = receipts.upload([("sken.png", photo(CODE, OTHER))], "company")
    second = receipts.add_part(first, "0,0,900,1000")
    assert receipts.read(FakeAI(found(), found()), second) == [second]
    [r] = receipts.waiting([second])
    assert r.row["state"] == "failed" and "viac bločkov" in r.row["error"] and receipts.count() == 2
    with pytest.raises(ValueError, match="väčšiu"):
        receipts.add_part(first, "")
    [pdf], _ = receipts.upload([("a.pdf", b"%PDF-1")], "company")
    with pytest.raises(ValueError, match="iba uložená fotka"):
        receipts.add_part(pdf, "0,0,100,100")


def test_split_while_ai_reads(jana):
    [first], _ = receipts.upload([("sken.png", photo(CODE, OTHER))], "company")

    class Delayed:
        def ask(self, *args):
            receipts.add_part(first, "0,500,900,1000")
            return {"documents": [found(), found()]}
    with pytest.raises(ValueError, match="medzitým"):
        receipts.read(Delayed(), first)
    assert receipts.count() == 2


def test_new_receipt_from_the_crop_window(jana):
    [first], _ = receipts.upload([("sken.png", photo(CODE, OTHER))], "company")
    client = FormClient(app)
    r = client.post(f"/p/firma/cesty/blocky/{first}/orezat?novy=1", data={"crop": "0,500,900,1000"})
    [card] = html.fromstring(f"<div>{r.text}</div>").xpath("//*[@data-receipt]")
    assert r.status_code == 200 and card.xpath(".//*[@data-crop]/@data-crop") == ["0,500,900,1000"]
    assert client.post(f"/p/firma/cesty/blocky/{first}/orezat?novy=1", data={"crop": ""}).status_code == 409
    assert receipts.count() == 2


def test_box_of_a_photo_made_smaller_for_ai(jana):
    class Seen(FakeAI):
        def ask(self, instructions, mime, data, schema):
            self.size = Image.open(io.BytesIO(data)).size
            assert f"{self.size[0]} x {self.size[1]} pixels" in instructions
            w, h = self.size
            return {"documents": [found(box=[w // 4, h // 4, w * 3 // 4, h * 3 // 4])]}
    out = io.BytesIO()
    Image.new("RGB", (2000, 2000), "white").save(out, "PNG")
    [receipt_id], _ = receipts.upload([("a.png", out.getvalue())], "company")
    service = Seen()
    receipts.read(service, receipt_id)
    assert service.size[0] < 2000 and (service.size[0] // 28 + 1) ** 2 <= receipts.MAX_PATCHES
    left, top, right, bottom = map(int, receipts.waiting()[0].row["crop"].split(","))
    assert abs(left - 480) < 5 and abs(bottom - 1520) < 5


@pytest.mark.parametrize("box", [None, [], [1, 2, 3], ["a", 1, 2, 3], [5, 5, 10, 10], [400, 400, 100, 100]])
def test_senseless_box_keeps_the_whole_photo(jana, box):
    add(found(box=box), data=photo(CODE))
    assert receipts.waiting()[0].row["crop"] == ""


def test_other_qr_codes_are_ignored(firm):
    offline = "01234567-89abcdef-01234567-89abcdef-01234567:88812345678900001:261210103000:12:4.5"
    assert receipts._codes(photo("https://example.com", CODE)) == [CODE]
    assert receipts._codes(photo(offline)) == [offline.upper()]


def test_same_day_and_amount_without_a_code(jana):
    travel.save(None, form(jana))
    add()
    confirm(receipts.waiting()[0])
    add(data=b"%PDF-2")
    assert "rovnakým dátumom a sumou" in receipts.waiting()[0].notes[0]


def test_unreadable_and_failed(jana):
    [a] = add(found(total=None, issued_on=None))
    [b], _ = receipts.upload([("b.pdf", b"%PDF-b")], "company")
    receipts.read(FakeAI(), b)
    [c], _ = receipts.upload([("c.pdf", b"%PDF-c")], "company")
    receipts.read(FakeAI(error="AI spí"), c)
    rows = [r.row for r in receipts.waiting([a, b, c])]
    assert {r["state"] for r in rows} == {"failed"}
    assert "Odfoť" in rows[0]["error"] and "Odfoť" in rows[1]["error"] and rows[2]["error"] == "AI spí"
    receipts.read(FakeAI(found()), c)  # again
    assert receipts.waiting([c])[0].row["state"] == "read"


def test_answers_of_ai_are_checked(jana):
    add(issued_on="2099-01-01", issued_at="25:99", total="-5", kind="nonsense", plate="ba 000-xx", unsure=["total", "x"], currency="czk",
        merchant="a\n b")
    [r] = receipts.waiting()
    assert (r.found["issued_on"], r.found["issued_at"], r.found["total"], r.found["kind"], r.found["plate"]) == ("", "", "", "other", "BA000XX")
    assert r.found["unsure"] == ["total"] and r.found["merchant"] == "a b"


def test_foreign_currency_is_not_taken_as_euro(jana):
    """The rate is not available, see conftest."""
    add(total="250", currency="CZK")
    [r] = receipts.waiting()
    assert r.form["amount"] == "" and "250,00 CZK" in r.notes[0] and "250,00 CZK" in r.form["note"]
    with pytest.raises(ValueError, match="nepodarilo načítať"):
        receipts.convert(r.row["id"], FormData(r.form | {"refuel_trips": ""}))


@pytest.fixture
def rates(monkeypatch):
    monkeypatch.setattr(exchange_rates, "for_trip", lambda currency, day: {("CZK", 12): D("25"), ("CZK", 11): D("20")}[currency, day.month])


def test_foreign_currency_is_converted(jana, rates):
    trip = travel.save(None, form(jana))
    add(total="250", currency="CZK", payer=jana)
    [r] = receipts.waiting()
    assert r.form["amount"] == "10.00" and "250,00 CZK, kurz 25 (ECB k 01.12.2026)" in r.notes[0]
    assert not r.ready  # the user looks at it first
    confirm(r)
    [d] = travel.load(trip).documents
    assert d["amount"] == "10.00" and d["note"].endswith("250,00 CZK, kurz 25")


def test_fuel_in_another_currency(jana, car, rates):
    add(found(**FUEL | {"currency": "CZK", "fuel_unit_price": "38.90", "total": "1560.67"}), payer=jana)
    add(found(**FUEL | {"currency": "CZK", "fuel_unit_price": "138.90", "total": "5572.67"}), data=b"%PDF-2", payer=jana)
    assert [r.form["refuel_price"] for r in receipts.waiting()] == ["1.5560", "5.5560"]


def test_conversion_follows_the_corrected_day(jana, rates):
    client = FormClient(app, base_url="http://127.0.0.1")
    [receipt_id] = add(total="250", currency="CZK", issued_on=None)
    [r] = receipts.waiting()
    assert r.form["amount"] == ""
    values = {k: v for k, v in r.form.items() if k != "refuel_trips"} | {"issued_on": "2026-11-30", "note": "Moja, 250,00 CZK"}
    page = client.post(f"/p/firma/cesty/blocky/{receipt_id}/kurz", data=values).text
    assert 'value="12,50"' in page and 'value="Moja, 250,00 CZK, kurz 20"' in page and "Prepočítať podľa dátumu" in page
    assert receipts.waiting()[0].form["amount"] == "12.50"
    assert "vyplň dátum" in client.post(f"/p/firma/cesty/blocky/{receipt_id}/kurz", data=values | {"issued_on": ""}).text


def test_same_foreign_receipt_twice(jana, rates):
    add(total="250", currency="CZK")
    add(found(total="250", currency="CZK"), data=b"%PDF-2")
    add(found(total="250"), data=b"%PDF-3")
    assert [r.repeated for r in receipts.waiting()] == [False, True, False]


# ---------- refuelling ----------

def test_refuel_belongs_to_the_vehicle_and_its_trips(jana, car):
    trip = travel.save(None, by_car(car, jana))
    later = travel.save(None, by_car(car, jana, starts_at="2026-12-11T08:00", ends_at="2026-12-11T16:00"))
    add(**FUEL, payer=jana)
    [r] = receipts.waiting()
    assert r.form["vehicle_id"] == str(car) and r.form["refuel_trips"] == [str(trip)]
    assert [t.id for t in r.refuel_trips] == [trip, later]
    confirm(r, refuel_trips=[str(trip), str(later)])
    for t in map(travel.load, (trip, later)):
        assert t.fuel_source == "receipt" and str(t.drive.price) == "1.40" and t.documents == []
    add(**FUEL | {"fuel_unit_price": "1.60", "fuel_quantity": "10"}, data=b"%PDF-2", payer=jana)
    confirm(receipts.waiting()[0])
    assert travel.load(trip).drive.price == travel.dec("1.5") and travel.load(later).drive.price == travel.dec("1.40")


def test_refuel_of_unknown_vehicle(jana, car):
    travel.save(None, by_car(car, jana))
    add(**FUEL | {"plate": "BA999ZZ"})
    [r] = receipts.waiting()
    assert r.form["vehicle_id"] == ""
    with pytest.raises(ValueError, match="patrí k vozidlu"):
        confirm(r)


# ---------- services ----------

def test_schema_keeps_the_rules_of_both_services():
    """https://platform.claude.com/docs/en/build-with-claude/structured-outputs/schema-rules, OpenAI wants all fields required."""
    def check(node):
        assert set(node) <= {"type", "description", "enum", "anyOf", "items", "properties", "required", "additionalProperties"}
        if "anyOf" in node:
            assert set(node) <= {"anyOf", "description"}
        if "enum" in node:
            assert node["type"] == "string" and all(isinstance(v, str) for v in node["enum"])
        if node.get("type") == "object":
            assert node["additionalProperties"] is False and node["required"] == list(node["properties"])
        for child in (*node.get("anyOf", ()), *node.get("properties", {}).values(), *([node["items"]] if "items" in node else ())):
            check(child)
    check(receipts.SCHEMA)


def claude(monkeypatch, status, body):
    sent = []

    def answer(request):
        sent.append(request)
        return httpx2.Response(status, json=body)
    monkeypatch.setattr(ai.Claude, "_client", lambda self, key: anthropic.Anthropic(
        api_key=key, max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(answer))))
    return sent


def message(stop_reason="end_turn", text='{"documents": []}'):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "stop_reason": stop_reason,
            "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}, "content": [{"type": "text", "text": text}]}


@pytest.mark.parametrize("mime, kind", [("application/pdf", "document"), ("image/jpeg", "image")])
def test_claude(monkeypatch, mime, kind):
    sent = claude(monkeypatch, 200, message())
    assert ai.PROVIDERS["claude"].ask("sk-test", "claude-opus-5-6", "Read", mime, b"x", receipts.SCHEMA) == {"documents": []}
    body = json.loads(sent[0].content)
    assert body["messages"][0]["content"][0]["type"] == kind and body["fallbacks"] == "default"
    assert sent[0].headers["authorization"] == "Bearer sk-test"
    ai.PROVIDERS["claude"].ask("sk-test", "claude-opus-5-6", "Read", "", b"", receipts.SCHEMA)  # only a text
    assert [part["type"] for part in json.loads(sent[1].content)["messages"][0]["content"]] == ["text"]


@pytest.mark.parametrize("status, body, error", [
    (200, message("schema_enforcement_failed", ""), "neočakávanú"), (200, message("max_tokens", '{"a'), "neočakávanú"),
    (401, {"type": "error", "error": {"type": "authentication_error", "message": "x"}}, "API kľúč"),
    (400, {"type": "error", "error": {"type": "invalid_request_error", "message": "credit balance is too low"}}, "credit balance"),
])
def test_claude_problems(monkeypatch, status, body, error):
    claude(monkeypatch, status, body)
    with pytest.raises(ai.AIError, match=error):
        ai.PROVIDERS["claude"].ask("sk-test", "claude-opus-5-6", "Read", "image/jpeg", b"x", receipts.SCHEMA)


class Answer:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


def test_chatgpt(monkeypatch):
    sent = {}

    def request(method, url, **kwargs):
        sent.update(kwargs, url=url)
        return Answer(200, {"status": "completed", "output": [{"type": "reasoning"}, {"type": "message", "content": [
            {"type": "output_text", "text": '{"documents": []}'}]}]})
    monkeypatch.setattr(ai.requests, "request", request)
    ask = lambda mime: ai.PROVIDERS["openai"].ask("sk-test", "gpt-6.2-sol", "Read", mime, b"x", receipts.SCHEMA)  # noqa: E731
    assert ask("image/jpeg") == {"documents": []} and sent["json"]["store"] is False
    assert sent["json"]["input"][0]["content"][0]["type"] == "input_image"
    ask("application/pdf")
    assert sent["json"]["input"][0]["content"][0]["type"] == "input_file"
    ai.PROVIDERS["openai"].ask("sk-test", "gpt-6.2-sol", "Read", "", b"", receipts.SCHEMA)  # only a text
    assert [part["type"] for part in sent["json"]["input"][0]["content"]] == ["input_text"]
    monkeypatch.setattr(ai.requests, "request", lambda *a, **k: Answer(429, None))
    with pytest.raises(ai.AIError, match="limit"):
        ask("image/jpeg")


# ---------- web ----------

def test_connection_is_outside_the_database(firm, monkeypatch):
    checked = []
    monkeypatch.setattr(ai.Claude, "check", lambda self, key, model: checked.append((key, model)))
    client = FormClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1))
    r = client.post("/p/firma/nastavenia/ai/pripojit", data={"service": "claude:claude-opus-5-6", "key": " sk-secret "})
    assert "AI je pripojená" in r.text and checked == [("sk-secret", "claude-opus-5-6")]
    path = db.DATA_DIR / "ai" / "firma.json"
    assert path.is_file()
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    assert "sk-secret" not in client.get("/p/firma/nastavenia?ai=1").text and "sk-secret" not in repr(ai.connection("firma"))
    client.post("/p/firma/nastavenia/ai/pripojit", data={"service": "claude:claude-sonnet-5-6", "key": ""})
    assert ai.connection("firma").key == "sk-secret"
    client.post("/p/firma/nastavenia/ai/pripojit", data={"service": "openai:gpt-6.2-sol", "key": ""})  # needs its own
    assert ai.connection("firma").provider_id == "claude"
    client.post("/p/firma/nastavenia/ai/odpojit")
    assert not path.exists()


def test_settings_explain_how_to_get_a_key(firm, monkeypatch):
    client = FormClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1))

    def section():
        return html.fromstring(client.get("/p/firma/nastavenia").text).xpath("//details[@id='ai']/div")[0]

    guides = section().xpath(".//details[@class='bank-guide']")
    for provider, guide in zip(ai.PROVIDERS.values(), guides, strict=True):
        assert provider.keys_url in guide.xpath(".//a/@href")
    help_link = "./p/a[@href='/p/firma/podnety#feedback']"
    assert section().xpath(help_link)
    monkeypatch.setattr(ai.Claude, "check", lambda self, key, model: None)
    ai.connect("firma", "claude:claude-opus-5-6", "sk-secret")
    assert not section().xpath(help_link)


def test_page(jana, car, monkeypatch):
    travel.save(None, by_car(car, jana))
    client = FormClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1))
    page = client.post("/p/firma/cesty/blocky", data={"payer": str(jana)}, files={"files": ("a.pdf", b"%PDF-1", "application/pdf")})
    assert "Nahraté súbory: 1" in page.text and "citat" not in str(page.url)  # no AI, nothing to read
    monkeypatch.setattr("app.main._ai", lambda: FakeAI(found(), found(total="9.99")))
    [r] = receipts.waiting()
    monkeypatch.setattr(FakeAI, "provider", ai.PROVIDERS["claude"], raising=False)
    cards = client.post(f"/p/firma/cesty/blocky/{r.row['id']}/precitat?karta=1")
    assert cards.text.count("data-receipt=") == 2 and "<html" not in cards.text and "9,99" in cards.text
    refused = client.post(f"/p/firma/cesty/blocky/{r.row['id']}/priradit", data=r.form | {"trip_id": "", "note": "moja poznámka"})
    assert "Vyber cestu, ku ktorej" in refused.text and "moja poznámka" in refused.text
    r = receipts.waiting()[0]
    assert "Bloček je pri ceste" in client.post(f"/p/firma/cesty/blocky/{r.row['id']}/priradit", data=r.form).text
    shot = client.post("/p/firma/cesty/blocky?kamera=1", data={"payer": "company"}, files={"files": ("k.png", photo(CODE), "image/png")})
    assert len(shot.json()["ids"]) == 1
    assert client.post("/p/firma/cesty/blocky", data={"payer": ""}, files={"files": ("k.pdf", b"%PDF-", "application/pdf")}).text.count("kto bločky zaplatil")


def test_waiting_and_assigned_are_apart_and_sorted_by_day(jana, car):
    trip = travel.save(None, by_car(car, jana))
    for day, merchant in (("2026-12-10", "Druhý"), (None, "Posledný"), ("2026-11-03", "Prvý")):
        add(found(issued_on=day, merchant=merchant), data=f"%PDF-{merchant}".encode())
    client = FormClient(app, base_url="http://127.0.0.1")
    page = client.get("/p/firma/cesty/blocky").text
    places = [page.index(x, page.index("<div data-receipts>")) for x in ("november 2026", "<b>Prvý", "december 2026", "<b>Druhý", "Bez dátumu", "<b>Posledný")]
    assert places == sorted(places) and "Čakajú (3)" in page and "Priradené (0)" in page
    confirm(receipts.waiting()[1], trip_id=str(trip))
    add(found(**FUEL), data=b"%PDF-fuel")
    fuel = next(r for r in receipts.waiting() if r.form["kind"] == "fuel")
    assert fuel.target == "Žilina"
    confirm(fuel)
    page = client.get("/p/firma/cesty/blocky?priradene=1&rok=2026").text
    assert "Čakajú (2)" in page and "Priradené (2)" in page and "Druhý" in page and "<b>Prvý" not in page
    assert page.count(f'href="/p/firma/cesty/{trip}">Žilina') == 2 and "56,17" in page and "/cesty/tankovania/1" in page
    assert "Čakajú (2)" in client.get("/p/firma/cesty/blocky?priradene=1&rok=2020").text  # no such year, shows the newest


def test_only_sure_receipts_are_confirmed_together(jana, car):
    trip = travel.save(None, by_car(car, jana))
    for n, values in enumerate((
            {}, dict(total="4.50"),                              # the second one is the same day and amount
            dict(total="1.00", city="Košice"), dict(total="2.00", unsure=["total"]), dict(total="3.00", currency="CZK"),
            dict(total=None), dict(total="5.00", issued_on="2026-06-01"), FUEL, dict(total="7.00"))):
        add(found(**values), data=f"%PDF-{n}".encode(), payer=jana)
    ready = [r for r in receipts.waiting() if r.ready]
    assert sorted((r.found["total"], r.ready) for r in ready) == [
        ("4.50", "dátum, miesto, čas"), ("56.17", "dátum, vozidlo"), ("7.00", "dátum, miesto, čas")]
    client = FormClient(app, base_url="http://127.0.0.1")
    assert "Potvrdiť, čo sedí (3)" in client.get("/p/firma/cesty/blocky").text
    chosen = [r.proposal for r in ready if r.found["total"] != "7.00"]
    page = client.post("/p/firma/cesty/blocky/potvrdit", data={"proposal": [*chosen, "999|x", "x"]}).text
    assert "Potvrdené bločky: 2" in page and "medzitým zmenil" in page
    loaded = travel.load(trip)
    assert [d["amount"] for d in loaded.documents] == ["4.50"] and [r["price"] for r in loaded.refuels] == ["1.40"]
    assert receipts.assign_ready(chosen) == (0, ["Niektorý bloček sa medzitým zmenil, skontroluj ho."])  # sent twice
    [left] = [r for r in receipts.waiting() if r.ready]
    receipts.travel.write("travel_receipts", left.row["id"], {"found_json": json.dumps(left.found | {"total": "8.00"})})
    assert receipts.assign_ready([left.proposal])[0] == 0  # not what the user saw
    assert "aspoň jeden" in client.post("/p/firma/cesty/blocky/potvrdit").text


def test_trip_from_chosen_receipts(jana, peter, car):
    client = FormClient(app, base_url="http://127.0.0.1")
    add(found(city="Nitra", issued_on="2026-12-08", issued_at="06:40", total="3.00"), data=b"%PDF-1", payer=jana)
    add(found(**FUEL | {"city": "Trnava", "issued_on": "2026-12-08"}), data=b"%PDF-2", payer=jana)
    add(found(kind="accommodation", merchant="Hotel Test", city="Nitra", issued_on="2026-12-09", issued_at="18:15", total=None), data=b"%PDF-3")
    add(found(issued_on=None), data=b"%PDF-4")
    ids = [r.row["id"] for r in receipts.waiting()]
    page = client.get(f"/p/firma/cesty/nova?blocky={','.join(map(str, ids))}").text
    assert 'value="2026-12-08T06:40"' in page and 'value="2026-12-09T18:15"' in page and 'name="destination" value="Nitra"' in page
    assert page.count('name="receipts"') == 3 and '<option value="private_car" selected>' in page
    assert f'name="crew" value="{jana}" checked' in page and f'name="crew" value="{peter}" checked' not in page

    data = {"starts_at": "2026-12-08T06:00", "ends_at": "2026-12-09T19:00", "origin": "Bratislava", "destination": "Nitra", "purpose": "Rokovanie",
            "transport": "private_car", "vehicle_id": str(car), "km": "190", "fuel_source": "receipt", "crew": [str(jana)],
            "receipts": ids[:3], "offered": ids[:3], f"amount_{ids[0]}": "3,00", f"amount_{ids[1]}": "56,17", f"amount_{ids[2]}": ""}
    for change, error in (({}, "Hotel Test, Nitra, suma"), ({f"amount_{ids[2]}": "80", "crew": [str(peter)]}, "musí byť v posádke"),
                          ({f"amount_{ids[2]}": "80", "fuel_source": "statistics", "fuel_prices": "1,5"}, "podľa dokladu"),
                          ({f"amount_{ids[2]}": "80", "km": ""}, "Kilometre")):
        refused = client.post("/p/firma/cesty/nova", data=data | change).text
        assert error in refused and refused.count('name="receipts"') == 3
    assert receipts.count() == 4 and travel.rows("SELECT * FROM travel_trips") == travel.rows("SELECT * FROM travel_refuels") == []
    saved = client.post("/p/firma/cesty/nova", data=data | {f"amount_{ids[2]}": "80"})
    assert "Cesta bola uložená" in saved.text
    [row] = travel.rows("SELECT id FROM travel_trips")
    trip = travel.load(row["id"])
    assert [(d["kind"], d["amount"], d["person_id"]) for d in trip.documents] == [("parking", "3.00", jana), ("accommodation", "80.00", None)]
    assert [r["price"] for r in trip.refuels] == ["1.40"] and trip.row["fuel_prices"] == "1.40" and receipts.count() == 1
    assert "už priradený" in client.post("/p/firma/cesty/nova", data=data).text and len(travel.rows("SELECT id FROM travel_trips")) == 1
    assert "nečakajú" in client.get(f"/p/firma/cesty/nova?blocky={ids[0]}").text


def test_receipts_use_the_frequent_route(jana, car):
    owner = travel.vehicles()[0]["person_id"]
    base = {"origin": "Bratislava", "destination": "Nitra", "vehicle_id": str(car), "purpose": "Servis"}
    travel.save_route(None, base | {"priority": "2", "km": "300"})
    travel.save_route(None, base | {"priority": "1", "km": "190"})
    add(found(city="NITRA"), data=b"%PDF-1")
    add(found(city="Nitra", kind="transport_ticket"), data=b"%PDF-2")
    parking, ticket = sorted(receipts.waiting(), key=lambda r: r.row["id"])
    values, crew = receipts.trip_proposal([parking], "Bratislava")
    assert (values["km"], values["purpose"], values["vehicle_id"], values["fuel_source"]) == (190, "Servis", str(car), "statistics")
    assert crew == {owner}
    values, crew = receipts.trip_proposal([parking, ticket], "Bratislava")
    assert "km" not in values and "transport" not in values and crew == set()


def test_proposal_has_the_country_of_the_destination(jana):
    add(found(city="Berlin", kind="accommodation"))
    values, _ = receipts.trip_proposal(receipts.waiting(), "Bratislava")
    assert (values["destination"], values["country"]) == ("Berlin", "Nemecko")


# ---------- scanner ----------

def osascript(monkeypatch, answer, pages=(), code=0):
    calls = []
    def run(command, **kwargs):
        calls.append(command[4:])
        files = []
        for n, page in enumerate(pages):
            files.append(f"{command[-1]}/{n}.jpeg")
            with open(files[-1], "wb") as f:
                f.write(page)
        return subprocess.CompletedProcess(command, code, json.dumps(answer | {"files": files} if isinstance(answer, dict) else answer).encode())
    monkeypatch.setattr(scanner, "AVAILABLE", True)
    monkeypatch.setattr(scanner.subprocess, "run", run)
    return calls


def test_scanned_pages_wait_like_uploaded_files(jana, monkeypatch):
    client = FormClient(app, base_url="http://127.0.0.1")
    P = f"/p/{db.current_path().stem}"
    osascript(monkeypatch, [{"id": "B", "name": "zebra"}, {"id": "A", "name": "Alfa"}])
    assert [s["name"] for s in client.get(f"{P}/cesty/skener").json()["scanners"]] == ["Alfa", "zebra"]
    calls = osascript(monkeypatch, {"error": ""}, [photo(CODE), photo(OTHER)])
    r = client.post(f"{P}/cesty/skener", data={"payer": "x", "scanner": "A"})
    assert r.status_code == 400 and calls == []  # the scanner did not start
    r = client.post(f"{P}/cesty/skener", data={"payer": "company", "scanner": "A"})
    assert len(r.json()["ids"]) == 2 and calls[0][:2] == ["scan", "A"]
    assert "už odfotený" in client.post(f"{P}/cesty/skener", data={"payer": "company", "scanner": "A"}).json()["error"]
    assert receipts.count() == 2


def test_scanner_problems(monkeypatch):
    osascript(monkeypatch, {"error": "Skener sa odpojil."})
    with pytest.raises(scanner.ScannerError, match="odpojil"):
        scanner.scan("A")
    osascript(monkeypatch, {"error": "Papier sa zasekol."}, [b"1"])
    assert scanner.scan("A") == [("sken 1.jpg", b"1")]  # what was scanned is not lost
    osascript(monkeypatch, {}, code=1)
    with pytest.raises(scanner.ScannerError, match="neodpovedá"):
        scanner.scanners()
    monkeypatch.setattr(scanner, "AVAILABLE", False)
    with pytest.raises(scanner.ScannerError, match="iba na Macu"):
        scanner.scanners()


# ---------- proposed trips ----------

def waiting_for(*documents):
    """documents: (payer, values of found)"""
    for n, (payer, values) in enumerate(documents):
        add(found(**({"total": f"{n + 1}.10"} | values)), data=b"%PDF-" + str(n).encode(), payer=payer)


def suggested(home="Bratislava"):
    return [(s.values["destination"], s.values["starts_at"][5:10], s.values["ends_at"][5:10], len(s.receipts))
            for s in receipts.suggestions(receipts.waiting(), home)]


def test_receipts_of_one_day_are_one_trip(jana, peter):
    waiting_for((jana, {}), (peter, {"kind": "food_or_groceries"}), ("company", FUEL | {"city": "Trnava"}), (jana, {"city": None}),
                (jana, {"city": "Nitra", "issued_on": "2026-12-11"}))
    assert suggested() == [("Žilina", "12-10", "12-10", 4), ("Nitra", "12-11", "12-11", 1)]


def test_people_in_two_towns_have_two_trips(jana, peter):
    waiting_for((jana, {}), (peter, {"city": "Nitra"}), (peter, FUEL | {"city": "Trnava"}), ("company", {"city": None}))
    assert sorted(suggested()) == [("Nitra", "12-10", "12-10", 2), ("Žilina", "12-10", "12-10", 1)]


def test_one_person_in_two_towns_has_one_trip(jana):
    waiting_for((jana, {}), (jana, {"city": "Martin"}))
    assert [s[1:] for s in suggested()] == [("12-10", "12-10", 2)]


def test_days_are_joined_by_a_hotel(jana):
    days = [(jana, {"issued_on": f"2026-12-{d}"}) for d in (14, 15, 16)]
    waiting_for(*days)
    travel.save_route(None, {"priority": "1", "origin": "Bratislava", "destination": "Žilina"})
    assert len(suggested()) == 3  # trips for a day to a town of a frequent route
    add(found(kind="accommodation", issued_on="2026-12-16", travel_on="2026-12-14", total="90"), data=b"%PDF-h")
    assert suggested() == [("Žilina", "12-14", "12-16", 4)]


def test_days_in_the_same_town_are_one_trip(jana, peter):
    waiting_for((jana, {"city": "Brno", "issued_on": "2026-12-14"}), (jana, {"issued_on": "2026-12-14", "issued_at": "22:05"}),
                (jana, FUEL | {"city": "Trnava", "issued_on": "2026-12-14"}), (jana, {"issued_on": "2026-12-15"}),
                (jana, {"city": "Martin", "issued_on": "2026-12-16"}), (jana, {"issued_on": "2026-12-16"}),
                (peter, {"issued_on": "2026-12-17"}), (jana, {"issued_on": "2026-12-18"}))
    assert suggested() == [("Žilina", "12-14", "12-16", 6), ("Žilina", "12-17", "12-17", 1), ("Žilina", "12-18", "12-18", 1)]


def offered(client, **query):
    answer = client.get("/p/firma/cesty/nova/blocky", params=query).json()
    rows = html.fromstring(f"<div>{answer['rows']}</div>")
    return answer, {int(b.get("value")): b.get("checked") is not None for b in rows.xpath("//input[@name='receipts']")}


def test_form_offers_receipts_of_those_days(jana):
    client = FormClient(app, base_url="http://127.0.0.1")
    waiting_for((jana, {"issued_on": "2026-12-14", "issued_at": "09:10"}), (jana, {"issued_on": "2026-12-15", "issued_at": "17:20"}),
                (jana, {"city": None, "issued_on": "2026-12-13"}), (jana, {"city": "Nitra", "issued_on": "2026-12-20"}))
    first, second, before, _ = sorted(r.row["id"] for r in receipts.waiting())
    page = html.fromstring(client.get(f"/p/firma/cesty/nova?blocky={first}").text)
    assert {int(b.get("value")): b.get("checked") is not None for b in page.xpath("//input[@name='receipts']")} == {
        first: True, second: True, before: False}  # the rest of the same trip is chosen, the day before only offered
    assert page.xpath("//input[@name='ends_at']/@value") == ["2026-12-15T17:20"]
    assert "už 14.12.2026 o 09:10 (Parkovisko Test, Žilina) a ešte 15.12.2026 o 17:20" in page.text_content()

    answer, rows = offered(client, blocky=str(first))  # what the user left out stays out
    assert rows == {first: True, second: False, before: False} and answer["values"]["ends_at"] == "2026-12-14T16:00" and answer["crew"] == [jana]
    answer, rows = offered(client, od="2026-12-15", do="2026-12-15")
    assert rows == {first: False, second: False} and answer["values"] == {}
    assert offered(client, blocky="²,x")[1] == {}


def test_stored_refuel_says_which_car_it_was(jana, car):
    owner = travel.vehicles()[0]["person_id"]
    travel.add_refuel(FormData({"vehicle_id": str(car), "refuel_on": "2026-12-10", "refuel_price": "1,5", "refuel_quantity": "40"}))
    [refuel] = travel.refuels()
    parking = add(found(), payer=owner)
    offer = receipts.offer(parking, "Bratislava")
    assert offer.refuels == {refuel["id"]} and offer.crew == {owner}
    assert [offer.values[k] for k in ("transport", "vehicle_id", "fuel_source")] == ["private_car", str(car), "receipt"]
    assert receipts.offer(parking, "Bratislava", "2026-12-08", "2026-12-09", own=True).refuels == set()  # days set by the user
    ticket = add(found(kind="transport_ticket", travel_on="2026-12-10", issued_at="17:43"), data=b"%PDF-2", payer=owner)
    offer = receipts.offer(parking + ticket, "Bratislava")
    assert "transport" not in offer.values and offer.refuels == set() and offer.values["ends_at"] == "2026-12-10T17:43"


def test_fuel_from_other_days_gives_only_the_price(jana, car):
    owner = travel.vehicles()[0]["person_id"]
    [parking] = add(found(), data=b"%PDF-1", payer=owner)
    [fuel] = add(found(**FUEL | {"city": "Trnava", "issued_on": "2026-12-04"}), data=b"%PDF-2", payer=owner)
    add(found(**FUEL | {"city": "Trnava", "issued_on": "2026-10-04"}), data=b"%PDF-3", payer=owner)  # too far
    client = FormClient(app, base_url="http://127.0.0.1")
    page = html.fromstring(client.get(f"/p/firma/cesty/nova?blocky={parking}").text)
    assert page.xpath("//input[@name='offered']/@value") == [str(parking)] and page.xpath("//input[@name='offered_fuel']/@value") == [str(fuel)]
    assert not page.xpath("//input[@name='refuel_file']")  # the same receipt cannot be uploaded twice

    days = {"od": "2026-12-10", "do": "2026-12-10"}
    answer = client.get("/p/firma/cesty/nova/blocky", params=days | {"blocky": f"{parking},{fuel}"}).json()
    assert (answer["values"]["starts_at"][:10], answer["values"]["vehicle_id"], answer["values"]["fuel_source"]) == ("2026-12-10", str(car), "receipt")
    assert "checked" in answer["fuel"] and answer["crew"] == [owner]
    answer = client.get("/p/firma/cesty/nova/blocky", params=days | {"blocky": str(fuel)}).json()
    assert "starts_at" not in answer["values"] and answer["values"]["transport"] == "private_car"

    data = {"starts_at": "2026-12-10T06:00", "ends_at": "2026-12-10T19:00", "origin": "Bratislava", "destination": "Žilina", "purpose": "Porada",
            "transport": "private_car", "vehicle_id": str(car), "km": "", "fuel_source": "receipt", "crew": [str(owner)],
            "receipts": [parking, fuel], "offered": [parking], "offered_fuel": [fuel], f"amount_{parking}": "4,50"}
    refused = html.fromstring(client.post("/p/firma/cesty/nova", data=data).text)
    assert refused.xpath("//input[@name='offered_fuel']/@value") == [str(fuel)] and len(refused.xpath("//input[@name='receipts'][@checked]")) == 2
    client.post("/p/firma/cesty/nova", data=data | {"km": "400"})
    [row] = travel.rows("SELECT id FROM travel_trips")
    assert [r["fueled_on"] for r in travel.load(row["id"]).refuels] == ["2026-12-04"]
    left = receipts.waiting()  # the near refuelling still suggests a trip to Trnava
    assert [r.form["issued_on"] for r in left] == ["2026-10-04", "2026-12-04"] and not left[1].repeated
    assert [s.values["destination"] for s in receipts.suggestions(left, "Bratislava")][-1] == "Trnava"


def test_added_receipt_is_offered_whatever_its_day(jana):
    [far] = add(issued_on="2026-11-03", payer=jana)
    client = FormClient(app, base_url="http://127.0.0.1")
    assert offered(client, od="2026-12-10", do="2026-12-10")[1] == {}
    assert offered(client, od="2026-12-10", do="2026-12-10", pridane=str(far))[1] == {far: False}
    answer, rows = offered(client, blocky=str(far), cele="1")
    assert rows == {far: True} and answer["values"]["starts_at"][:10] == "2026-11-03"


def test_foreign_receipts_in_the_trip_form(jana, car, monkeypatch):
    def rate(currency, day):
        if currency != "CZK":
            raise exchange_rates.ExchangeError("bez kurzu")
        return D("25")
    monkeypatch.setattr(exchange_rates, "for_trip", rate)
    owner = travel.vehicles()[0]["person_id"]
    [fuel] = add(found(**FUEL | {"city": "Brno", "currency": "CZK", "total": "1500", "fuel_unit_price": "37.50"}), data=b"%PDF-1", payer=owner)
    [coffee] = add(found(kind="food_or_groceries", city="Brno", currency="CZK", total="100"), data=b"%PDF-2", payer=owner)
    [other] = add(found(city="Brno", currency="PLN", total="20"), data=b"%PDF-3", payer=owner)
    with db.tx() as c:  # read by an older version, without the rate
        c.execute("UPDATE travel_receipts SET found_json = json_remove(found_json, '$.exchange') WHERE id = ?", (coffee,))
    client = FormClient(app, base_url="http://127.0.0.1")
    page = client.get(f"/p/firma/cesty/nova?blocky={fuel}").text
    assert f'name="amount_{coffee}" value="4,00"' in page and f'name="price_{fuel}" value="1,5000"' in page and f'name="amount_{other}" value=""' in page
    assert page.count("CZK, kurz 25 (ECB k 01.12.2026)") == 2 and page.count("Kurz nie je načítaný") == 1
    data = {"starts_at": "2026-12-10T06:00", "ends_at": "2026-12-10T19:00", "origin": "Bratislava", "destination": "Brno", "purpose": "Rokovanie",
            "transport": "private_car", "vehicle_id": str(car), "km": "260", "fuel_source": "receipt", "crew": [str(owner)],
            "receipts": [fuel, coffee], "offered": [fuel, coffee, other], f"amount_{coffee}": "4,00", f"price_{fuel}": "1,49"}
    assert "Cesta" in client.post("/p/firma/cesty/nova", data=data).text
    [row] = travel.rows("SELECT id FROM travel_trips")
    trip = travel.load(row["id"])
    assert [r["price"] for r in trip.refuels] == ["1.49"] and [d["amount"] for d in trip.documents] == ["4.00"] and receipts.count() == 1


def test_days_are_joined_by_tickets_there_and_back(jana):
    ticket = {"kind": "transport_ticket", "city": None, "issued_on": "2026-12-01"}
    waiting_for((jana, ticket | {"travel_on": "2026-12-14", "travel_to": "Košice"}), (jana, {"city": "Košice", "issued_on": "2026-12-15"}),
                (jana, ticket | {"travel_on": "2026-12-16", "travel_to": "Bratislava"}))
    assert suggested() == [("Košice", "12-14", "12-16", 3)]


def test_what_is_not_suggested(jana, monkeypatch):
    travel.save(None, form(jana))
    waiting_for((jana, {}), (jana, {"city": "Bratislava", "issued_on": "2026-12-11"}), (jana, {"city": None, "issued_on": "2026-12-12"}),
                (jana, {"issued_on": "2025-11-10"}), (jana, {"issued_on": "2026-11-10"}))
    travel.close("2026-11")
    assert suggested() == []  # has a trip, home, unknown place, too old, a closed month
    add(found(city="Nitra", issued_on="2026-12-17"), data=b"%PDF-a", payer=jana)
    add(found(city="Nitra", issued_on="2026-12-17"), data=b"%PDF-b", payer=jana)
    assert suggested() == [("Nitra", "12-17", "12-17", 1)]  # the second one is the same receipt


def test_page_with_suggestions(jana):
    db.save_settings({"company_city": "Bratislava"})
    waiting_for((jana, {}), (jana, {"city": "Nitra", "issued_on": "2026-12-11"}))
    client = FormClient(app, base_url="http://127.0.0.1")
    page = client.get("/p/firma/cesty/blocky").text
    ids = [r.row["id"] for r in receipts.waiting()]
    assert page.count("Skontrolovať a vytvoriť") == 2 and f"/cesty/nova?blocky={ids[0]}" in page and "(návrh)" in page

    def save(receipt_id, destination, day):
        return client.post("/p/firma/cesty/nova", data={
            "starts_at": f"{day}T08:00", "ends_at": f"{day}T16:00", "origin": "Bratislava", "destination": destination, "purpose": "Servis",
            "transport": "train", "crew": str(jana), "receipts": str(receipt_id), "offered": str(receipt_id), f"amount_{receipt_id}": "4,50"}).text
    assert "Zostávajúce návrhy: 1" in save(ids[0], "Žilina", "2026-12-10")
    assert "Cesta bola uložená" in save(ids[1], "Nitra", "2026-12-11") and receipts.count() == 0


def test_deleted_trip_returns_its_receipts(jana):
    """Assigning moves a receipt to the trip, so deleting the trip used to delete the uploaded file as well."""
    trip = travel.save(None, form(jana, starts_at="2026-12-10T08:00", ends_at="2026-12-12T16:00"))
    for n, day in enumerate(("2026-12-10", "2026-12-12", "2026-11-20")):  # the last one is a ticket bought in advance
        add(found(issued_on=day, total=f"{n + 1}.50", merchant=f"Obchod {n}", kind="transport_ticket" if n == 2 else "other"),
            data=b"%PDF-" + bytes([65 + n]), payer=jana)
    for r in receipts.waiting():
        confirm(r, trip_id=str(trip), amount="9.90" if r.form["amount"] == "2.50" else r.form["amount"])
    travel.add_document(travel.load(trip), {"kind": "other", "issued_on": "2026-12-10", "amount": "7"})  # without a file
    assert receipts.count() == 0 and len(travel.load(trip).documents) == 4

    client = FormClient(app, base_url="http://127.0.0.1")
    assert "Doklady so súborom sa vrátia" in client.get(f"/p/firma/cesty/{trip}").text
    assert "Doklady vrátené medzi čakajúce bločky: 3" in client.post(f"/p/firma/cesty/{trip}/zmazat").text
    assert travel.load(trip) is None and travel.rows("SELECT * FROM travel_documents") == []
    back = receipts.waiting()
    assert [(r.form["issued_on"], r.form["amount"], r.form["note"], r.form["person_id"], r.notes) for r in back] == [
        ("2026-11-20", "3.50", "Obchod 2, Žilina", str(jana), []), ("2026-12-10", "1.50", "Obchod 0, Žilina", str(jana), []),
        ("2026-12-12", "9.90", "Obchod 1, Žilina", str(jana), [])]
    assert receipts.file(back[1].row["id"])["data"] == b"%PDF-A"
    assert receipts.upload([("znova.pdf", b"%PDF-A")], "company")[1] == ["znova.pdf: tento súbor je už nahratý."]

    trip = travel.save(None, form(jana, starts_at="2026-12-10T08:00", ends_at="2026-12-12T16:00"))
    for r in receipts.waiting():
        assert r.best.trip.id == trip and "miesto" in r.best.reasons
        confirm(r)
    assert receipts.count() == 0 and len(travel.load(trip).documents) == 3


def test_returned_receipts_suggest_the_trip_again(jana):
    trip = travel.save(None, form(jana, destination="Berlin", starts_at="2026-12-08T08:00", ends_at="2026-12-10T16:00"))
    for n, (day, city) in enumerate((("2026-12-08", "Soutice"), ("2026-12-09", "Berlin"), ("2026-12-10", "Drochow"))):
        add(found(issued_on=day, city=city, kind="other", total=f"{n + 1}"), data=b"%PDF-" + bytes([65 + n]), payer=jana)
    for r in receipts.waiting():
        confirm(r, trip_id=str(trip))
    assert receipts.delete_trip(travel.load(trip)) == 3
    assert suggested() == [("Berlin", "12-08", "12-10", 3)]


def test_receipts_of_a_closed_month_stay_at_the_trip(jana):
    trip = travel.save(None, form(jana, starts_at="2026-11-10T08:00", ends_at="2026-11-10T16:00"))
    add(issued_on="2026-11-10", payer=jana)
    confirm(receipts.waiting()[0])
    travel.close("2026-11")
    with pytest.raises(ValueError, match="november 2026"):
        receipts.delete_trip(travel.load(trip))
    assert receipts.count() == 0 and len(travel.load(trip).documents) == 1


def test_returned_refuelling_of_a_company_car(jana):
    car_id = travel.write("travel_cars", None, {"name": "Octavia", "plate": "BA 123 XY", "started_on": "2026-01-01", "started_km": 0})
    trip = travel.save(None, form(jana, transport="company_car"))
    travel.add_document(travel.load(trip), {"kind": "fuel", "issued_on": "2026-12-10", "amount": "56.17", "car_id": str(car_id),
                                            "quantity": "40.12"}, "a.pdf", b"%PDF-1")
    receipts.delete_trip(travel.load(trip))
    [r] = receipts.waiting()
    assert (r.form["vehicle_id"], r.form["amount"], r.form["refuel_quantity"]) == (f"car:{car_id}", "56.17", "40.12")


def test_returned_file_that_is_already_waiting(jana):
    trip = travel.save(None, form(jana))
    values = {"kind": "other", "issued_on": "2026-12-10", "amount": "7"}
    for _ in range(2):
        travel.add_document(travel.load(trip), values, "a.pdf", b"%PDF-1")
    travel.add_document(travel.load(trip), values, "b.pdf", b"%PDF-2")
    receipts.delete_trip(travel.load(trip))
    assert receipts.count() == 3 and len({r["sha256"] for r in travel.rows("SELECT sha256 FROM travel_receipts")}) == 3


def test_upload_reads_only_current_batch(firm, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    [previous], _ = receipts.upload([("old.pdf", b"%PDF-old")], "company")
    monkeypatch.setattr("app.main._ai", lambda: FakeAI(found()))
    response = FormClient(app).post("/p/firma/cesty/blocky", data={"payer": "company"}, follow_redirects=False,
                                    files=[("files", ("a.pdf", b"%PDF-a")), ("files", ("b.pdf", b"%PDF-b"))])
    query = parse_qs(urlsplit(response.headers["location"]).query)
    wanted = {r.row["id"] for r in receipts.waiting()} - {previous}
    assert len(wanted) == 2 and set(map(int, query["citat"][0].split(","))) == wanted


# ---------- time of the trip ----------

def test_departure_is_estimated_from_the_first_receipt(jana, car):
    travel.save_route(None, {"origin": "Bratislava", "destination": "Žilina", "vehicle_id": str(car), "purpose": "Servis", "priority": "1", "km": "400"})
    add(found(issued_at="09:10"), data=b"%PDF-1")
    add(found(issued_at="17:20"), data=b"%PDF-2")
    values, _ = receipts.trip_proposal(receipts.waiting(), "Bratislava")
    assert (values["starts_at"], values["ends_at"]) == ("2026-12-10T06:30", "2026-12-10T20:00")  # 2,5 hours each way, whole quarters


def test_departure_without_the_distance_or_past_midnight(jana, car):
    add(found(issued_at="01:10"), data=b"%PDF-1")
    values, _ = receipts.trip_proposal(receipts.waiting(), "Bratislava")
    assert values["starts_at"] == "2026-12-10T01:10"
    travel.save_route(None, {"origin": "Bratislava", "destination": "Žilina", "vehicle_id": str(car), "purpose": "Servis", "priority": "1", "km": "400"})
    values, _ = receipts.trip_proposal(receipts.waiting(), "Bratislava")
    assert values["starts_at"] == "2026-12-10T00:00"  # a guess does not add a day


def test_too_late_departure(jana):
    add(found(issued_at="09:10"))
    [receipt] = receipts.waiting()
    late = lambda start, km, town="Žilina": receipts.hurry([receipt], town, f"2026-12-10T{start}", km)  # noqa: E731
    assert "bol v cieli už 10.12.2026 o 09:10" in late("08:00", 400)
    assert late("07:00", 400) == "" and late("08:00", 0) == "" and "neskoro" in late("09:30", 0)
    assert late("09:30", 400, "Nitra") == ""  # proves nothing about another town


def test_form_gets_the_first_receipt_and_the_office_as_the_source(jana, car):
    client = FormClient(app, base_url="http://127.0.0.1")
    waiting_for((jana, {"issued_on": "2026-12-14", "issued_at": "09:10"}))
    [receipt] = receipts.waiting()
    answer, _ = offered(client, blocky=str(receipt.row["id"]))
    assert answer["arrival"] == "2026-12-14T09:10" and answer["values"]["fuel_source"] == "statistics"
    page = html.fromstring(client.get("/p/firma/cesty/nova").text)
    assert page.xpath("//select[@name='fuel_source']/option[@selected]/@value") == ["statistics"]
