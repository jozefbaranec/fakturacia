"""Optional end-to-end checks. Run explicitly with pytest and Playwright installed.

The fixture uses a temporary company and a loopback port. No scheduled tasks,
real AI calls, bank access, e-mail or application's normal data directory.
"""

import os
import socket
import sys
import threading
import time
from decimal import Decimal

import pytest
import uvicorn

from app import ai, exchange_rates, logbook, main, receipts, travel
from tests.test_receipts import CODE, OTHER, FakeAI, found, photo
from tests.test_travel import firm, jana  # noqa: F401


@pytest.fixture
def local_app(jana):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(main.app, lifespan="off", log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline, "Server did not start"
                time.sleep(0.05)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}/p/firma/cesty"
        finally:
            server.should_exit = True
            thread.join(5)


@pytest.fixture(params=[("chromium", 1280), ("webkit", 390), ("firefox", 1024)], ids=["chromium", "webkit", "firefox"])
def page(request, tmp_path):
    from playwright.sync_api import sync_playwright

    name, width = request.param
    with sync_playwright() as pw:
        options = {}
        if sys.platform == "darwin" and name == "firefox":
            # Give Firefox a writable, isolated profile even when the real home is read-only.
            (tmp_path / "Library/Application Support/Firefox").mkdir(parents=True)
            options["env"] = dict(os.environ, HOME=str(tmp_path), CFFIXED_USER_HOME=str(tmp_path))
        viewport = {"width": width, "height": 850}
        if name == "firefox":
            browser = pw.firefox.launch_persistent_context(
                tmp_path / "profile", headless=True, viewport=viewport, **options)
        else:
            browser = getattr(pw, name).launch(headless=True)
        try:
            if name == "firefox":
                page = browser.pages[0] if browser.pages else browser.new_page()
            else:
                page = browser.new_page(viewport=viewport)
            page.set_default_timeout(10000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            yield page
            assert not errors
        finally:
            browser.close()


def test_trip_to_monthly_close(local_app, page, monkeypatch):
    base = local_app

    def field(name):
        return page.locator(f'[name="{name}"]').first

    def fill(**values):
        for name, value in values.items():
            field(name).fill(value)

    monkeypatch.setattr(exchange_rates, "for_trip", lambda currency, day: Decimal("24.357"))
    page.goto(base + "/nova")
    fill(starts_at="2026-11-10T08:00", ends_at="2026-11-10T07:00", origin="Nitra", destination="Žilina", purpose="Porada")
    field("transport").select_option("train")
    field("crew").check()
    assert not field("stay_country").is_visible()
    field("country").select_option("Nemecko")
    assert (field("stay_country").input_value(), field("stay_rate").input_value()) == ("Nemecko", "45")
    page.locator("[data-add-stay]").click()
    transit = page.locator("[data-stay]").last
    transit.locator("[name=stay_country]").select_option("Česko")
    page.wait_for_function("document.querySelectorAll('[name=stay_exchange]')[1].value === '24,357'")
    assert transit.locator("[name=stay_rate]").input_value() == "600" and field("country").input_value() == "Nemecko"
    page.locator("[data-remove-stay]").first.click()  # what is left is the destination
    assert field("country").input_value() == "Česko"
    field("country").select_option("Rakúsko")
    assert field("stay_country").input_value() == "Rakúsko" and not field("stay_exchange").is_visible()
    field("country").select_option("")
    assert not field("stay_country").is_visible()
    page.locator("form[data-travel] button.primary").click()
    page.get_by_text("Koniec cesty musí byť po jej začiatku.").first.wait_for()
    assert field("purpose").input_value() == "Porada"
    fill(ends_at="2026-11-10T16:00")
    page.locator("form[data-travel] button.primary").click()
    page.wait_for_url("**/cesty/1?*")
    field("kind").select_option("parking")
    fill(amount="5,00")
    field("person_id").select_option("1")
    page.locator("form.document-form button").last.click()
    page.get_by_text("Doklad bol pridaný").first.wait_for()
    assert str(travel.load(1).total) == "14.30"

    page.goto(base + "/pravidelne")
    fill(first="2026-11-16", last="2026-11-30", leaves_at="08:00", returns_at="16:00",
         origin="Nitra", destination="Trnava", purpose="Servis")
    field("transport").select_option("company_car")
    field("crew").check()
    field("weekdays").check()
    page.locator("[value=dni]").click()
    page.locator("[data-days]").wait_for()
    chosen = page.locator("[name=days]:checked")
    total = chosen.count()
    assert total == 3
    chosen.first.uncheck()
    assert int(page.locator("[data-count]").inner_text()) == total - 1
    page.locator("[value=vytvorit]").click()
    page.wait_for_url("**/cesty?*")
    assert len(travel.in_month("2026-11")) == total

    asked = []

    class Service(FakeAI):
        provider = ai.PROVIDERS["claude"]

        def ask(self, instructions, mime, data, schema):
            asked.append(data)
            return super().ask(instructions, mime, data, schema)

    def upload(data):
        page.goto(base + "/blocky")
        field("payer").select_option("1")
        field("files").set_input_files({"name": "doklad.pdf", "mimeType": "application/pdf", "buffer": data})
        page.locator("[data-upload] button.primary").click()

    upload(b"%PDF-old")
    page.locator("[data-receipt]").first.wait_for()
    with monkeypatch.context() as m:
        m.setattr(main, "_ai", lambda: Service(found()))
        upload(b"%PDF-new")
        page.locator('[data-receipt="2"][data-state="read"]').wait_for()
        page.wait_for_url("**/blocky?msg=*")
        assert asked == [b"%PDF-new"]
        assert page.locator('[data-receipt="1"][data-state="new"]').count() == 1

    page.goto(base + "/pravidelne")
    fill(first="2026-12-10", last="2026-12-10", leaves_at="08:00", returns_at="16:00",
         origin="Nitra", destination="Žilina", purpose="Školenie")
    field("transport").select_option("train")
    field("crew").check()
    page.locator('[name=weekdays][value="3"]').check()
    page.locator("[value=dni]").click()
    page.locator("[data-days]").get_by_text("4,50 €", exact=False).wait_for()
    receipts.read(FakeAI(found(total="19.90")), 2)
    page.locator("[value=vytvorit]").click()
    page.get_by_text("Bločky sa medzitým zmenili.", exact=False).first.wait_for()
    assert not travel.in_month("2026-12")
    page.locator("[data-days]").get_by_text("19,90 €", exact=False).wait_for()
    page.locator("[value=vytvorit]").click()
    page.wait_for_url("**/cesty?*")
    [confirmed] = travel.in_month("2026-12")
    assert confirmed.documents[0]["amount"] == "19.90"

    logbook.save_car(None, dict(name="Vozidlo", plate="TT999TT", started_on="2026-11-01", started_km="10000"))
    bulk = "/kniha-jazd/doplnit?auto=1&mesiac=2026-11"
    waiting = logbook.trips_without_rides("2026-11")[0]
    page.goto(f"{base}/{waiting.id}")
    states = lambda: [i.input_value() for i in page.locator("[data-km_there]").all()]  # noqa: E731
    page.locator("[data-km_start]").fill("44000")
    page.locator("[data-km_end]").fill("44500")
    assert states() == ["44250"]
    page.locator("[data-add-stop]").click()
    assert states() == ["44250", "44375"]
    page.locator("[data-km_there]").first.fill("44100")
    assert states() == ["44100", "44300"]
    page.locator("[data-km_end]").fill("44700")
    assert states() == ["44100", "44400"]
    page.locator("[data-remove-stop]").first.click()
    assert states() == ["44350"] and not page.locator("[data-remove-stop]").first.is_visible()

    page.goto(base + bulk)
    for key, value in dict(km_start="10000", arrived="09:00", km_there="10045", left="15:00", km_end="10090").items():
        page.locator(f"[data-{key}]").first.fill(value)
    page.locator("[data-fill] button.primary").click()
    page.wait_for_url("**/kniha-jazd?*")
    assert logbook.month(1, "2026-11")["km"] == 90

    overview = "?year=2026&mesiac=2026-11"
    page.goto(base + overview)
    page.locator('[action$="/2026-11/uzavriet"] button').click()
    page.locator('[action$="/2026-11/otvorit"]').wait_for()
    assert travel.is_closed("2026-11")
    page.goto(base + "/1")
    assert not page.locator("form.document-form").count()
    page.goto(base + overview)
    page.locator('[action$="/2026-11/otvorit"] button').click()
    page.locator('[action$="/2026-11/uzavriet"]').wait_for()
    assert not travel.is_closed("2026-11")

    for path in [overview, "/nova", "/1", "/1/upravit", "/blocky", "/kniha-jazd?mesiac=2026-11", bulk, "/pravidelne", "/udaje"]:
        assert page.goto(base + path).status == 200
        page.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
        for width in [320, 390, 640, 768, 1024, 1280]:
            page.set_viewport_size({"width": width, "height": 850})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), (path, width)

    page.goto(base + "/blocky")
    page.locator('a[href$="/nastavenia?ai=1#ai"]').first.click()
    page.locator("#ai input[name=key]").wait_for()
    assert page.locator("#ai details.bank-guide").count() == 2
    page.locator("#toggle-rows").click()
    assert page.locator("details.setting[open]").count() == 0
    page.locator("#toggle-rows").click()
    assert page.locator("details.setting:not([open])").count() == 0


def test_wrong_year_is_stopped_in_the_form(local_app, page):
    page.goto(f"{local_app}/nova")
    ending, back = page.locator("[name=ends_at]"), page.locator("[name=abroad_to]")
    valid = "input => input.checkValidity()"
    ending.fill("0226-12-10T12:00")
    assert not ending.evaluate(valid)
    ending.fill("2026-12-10T12:00")
    assert ending.evaluate(valid)
    page.locator("[name=country]").select_option("Nemecko")
    page.locator("[data-own-days]").click()
    back.fill("0226-12-10T12:00")
    assert not back.evaluate(valid)
    page.locator("[name=country]").select_option("")
    assert back.is_disabled() and back.evaluate(valid)  # hidden, must not block saving


def test_photo_split_in_the_crop_window(local_app, page):
    [first], _ = receipts.upload([("sken.png", photo(CODE, OTHER))], "company")
    page.goto(local_app + "/blocky")
    page.locator(f'[data-receipt="{first}"] summary').click()
    page.locator(f'[data-receipt="{first}"] [data-crop]').click()
    view = page.locator("[data-crop-view]")
    status = page.locator("[data-crop-status]")

    def mark(top, bottom):
        r = view.bounding_box()
        page.mouse.move(r["x"] + r["width"] * 0.1, r["y"] + r["height"] * top)
        page.mouse.down()
        page.mouse.move(r["x"] + r["width"] * 0.9, r["y"] + r["height"] * bottom, steps=4)
        page.mouse.up()

    page.wait_for_function("document.querySelector('[data-crop-view] img').naturalWidth > 0")
    page.locator("[data-crop-new]").click()
    assert "Najprv" in status.inner_text()
    mark(0.55, 0.95)
    if folder := os.environ.get("SCREENSHOTS"):
        page.screenshot(path=f"{folder}/crop-{page.viewport_size['width']}.png")
    page.locator("[data-crop-new]").click()
    status.get_by_text("Nový bloček je uložený.", exact=False).wait_for()
    assert page.locator(".crop-area").is_hidden()
    mark(0.05, 0.45)
    page.locator("[data-crop-save]").click()
    page.locator("[data-cropper]").wait_for(state="hidden")
    assert page.locator("[data-receipt]").count() == 2
    if folder:
        page.wait_for_load_state("networkidle")
        page.screenshot(path=f"{folder}/list-{page.viewport_size['width']}.png", full_page=True)
    old, new = ([int(x) for x in r.row["crop"].split(",")] for r in receipts.waiting())
    assert old[3] < 500 < new[1]
    # the new card works without a reload
    page.locator("[data-receipt]").nth(1).locator("[data-crop]").click()
    page.locator(".crop-area").wait_for()


def test_receipts_are_added_in_the_trip_form(local_app, page, monkeypatch):
    class Service(FakeAI):
        provider = ai.PROVIDERS["claude"]

    monkeypatch.setattr(main, "_ai", lambda: Service(found(kind="food_or_groceries")))
    page.goto(local_app + "/nova")
    page.locator("[name=purpose]").fill("Porada")

    def upload(data):
        page.locator("[data-add-open]").click()
        page.locator("[name=payer]").select_option("1")
        page.locator("[name=files]").set_input_files({"name": "doklad.pdf", "mimeType": "application/pdf", "buffer": data})
        page.locator("[data-upload] button.primary").click()
        page.locator("[data-add]").wait_for(state="hidden")

    upload(b"%PDF-first")  # nothing is filled in, so the trip follows the receipt
    page.locator('[name=receipts][value="1"]:checked').wait_for()
    assert page.locator("[name=starts_at]").input_value()[:10] == "2026-12-10"
    assert page.locator("[name=destination]").input_value() == "Žilina" and page.locator("[name=purpose]").input_value() == "Porada"
    assert page.locator("[name=crew][value='1']").is_checked()

    monkeypatch.setattr(main, "_ai", lambda: Service(found(issued_on="2026-11-03", total="9.00")))
    upload(b"%PDF-second")  # another trip, only shown
    page.locator('[name=receipts][value="2"]').wait_for()
    assert not page.locator('[name=receipts][value="2"]').is_checked() and page.locator('[name=receipts][value="1"]').is_checked()
    assert page.locator("[name=starts_at]").input_value()[:10] == "2026-12-10"
    if folder := os.environ.get("SCREENSHOTS"):
        page.screenshot(path=f"{folder}/trip-{page.viewport_size['width']}.png", full_page=True)

    monkeypatch.setattr(main.scanner, "AVAILABLE", True)
    monkeypatch.setattr(main.scanner, "scanners", lambda: [{"id": "A", "name": "Skener"}])
    monkeypatch.setattr(main.scanner, "scan", lambda device: [("sken 1.pdf", b"%PDF-scan")])
    monkeypatch.setattr(main, "_ai", lambda: Service(found(total="7.00")))
    for path in ("/nova", "/blocky"):
        page.goto(local_app + path)
        if path == "/nova":
            page.locator("[data-add-open]").click()
        else:
            monkeypatch.setattr(main.scanner, "scan", lambda device: [("sken 1.pdf", b"%PDF-scan2")])
        page.locator("[name=payer]").select_option("1")
        page.locator("[data-scan-open]").click()
        page.locator("[data-scan-start]:enabled").click()
        page.locator('[name=receipts][value="3"]:checked' if path == "/nova" else '[data-receipt="4"][data-state="read"]').wait_for()


def test_countries_follow_the_destination(local_app, page, monkeypatch):
    monkeypatch.setattr(exchange_rates, "for_trip", lambda currency, day: Decimal("24.357"))
    page.goto(local_app + "/nova")

    def go(destination, *countries):
        page.locator("[name=destination]").fill(destination)
        page.locator("[name=purpose]").focus()
        page.wait_for_function("wanted => [...document.querySelectorAll('[data-abroad]:not([hidden]) [name=stay_country]')].map(s => s.value).join() === wanted",
                               arg=",".join(countries))

    go("Berlin", "Nemecko")
    assert page.locator("[name=stay_rate]").input_value() == "45"
    go("Berlin, Praha", "Nemecko", "Česko")
    go("Viedeň", "Rakúsko")
    go("Žilina")
    assert page.locator("[name=country]").input_value() == ""


def test_border_crossings_follow_the_trip(local_app, page, monkeypatch):
    monkeypatch.setattr(exchange_rates, "for_trip", lambda currency, day: Decimal("24.357"))
    page.goto(local_app + "/nova")
    starts, ends = page.locator("[name=starts_at]"), page.locator("[name=ends_at]")
    entered, back = page.locator("[name=stay_entered]"), page.locator("[name=abroad_to]")
    clock, clock_back = page.locator("[data-clock-of=stay_entered] input").first, page.locator("[data-clock-of=abroad_to] input")

    def trip(start, end):
        for field, value in ((starts, start), (ends, end)):
            field.fill(value)
            field.dispatch_event("change")

    def crossings():
        return entered.first.input_value(), back.input_value()

    trip("2026-11-14T08:00", "2026-11-14T18:00")
    page.locator("[name=country]").select_option("Rakúsko")
    assert clock.is_visible() and clock_back.is_visible() and not entered.is_visible() and not back.is_visible()
    assert crossings() == ("2026-11-14T08:00", "2026-11-14T18:00")
    trip("2026-11-16T07:00", "2026-11-17T19:00")
    assert crossings() == ("2026-11-16T07:00", "2026-11-17T19:00")
    clock.fill("09:15")
    clock_back.fill("17:30")
    trip("2026-11-18T07:00", "2026-11-19T19:00")  # the written times stay
    assert crossings() == ("2026-11-18T09:15", "2026-11-19T17:30")
    trip("2026-11-18T22:00", "2026-11-20T01:00")  # over midnight
    assert crossings() == ("2026-11-19T09:15", "2026-11-19T17:30")

    trip("2026-11-18T07:00", "2026-11-19T19:00")
    page.locator("[data-add-stay]").click()
    assert entered.first.is_visible() and back.is_visible() and not clock.is_visible()
    assert entered.last.input_value() == "" and crossings() == ("2026-11-18T09:15", "2026-11-19T17:30")
    page.locator("[data-remove-stay]").last.click()
    assert clock.is_visible() and not entered.is_visible()
    clock.fill("07:00")
    page.locator("[data-add-stay]").click()
    assert entered.first.input_value() == ""  # the added country may be the first one
    page.locator("[data-remove-stay]").last.click()
    assert crossings() == ("2026-11-18T07:00", "2026-11-19T17:30")

    page.locator("[data-own-days]").click()
    entered.fill("2026-11-19T06:00")
    page.locator("[name=origin]").fill("Nitra")
    page.locator("[name=destination]").fill("Viedeň")
    page.locator("[name=purpose]").fill("Porada")
    page.locator("[name=transport]").select_option("train")
    page.locator("[name=crew]").check()
    page.locator("form[data-travel] button.primary").click()
    page.wait_for_url("**/cesty/1?*")
    page.goto(local_app + "/1/upravit")
    assert entered.is_visible() and crossings() == ("2026-11-19T06:00", "2026-11-19T17:30")  # a day of its own stays
