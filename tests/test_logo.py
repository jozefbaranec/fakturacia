import io

import pypdf
import pytest
from PIL import Image

from app import db, invoices, logo, pdf, profiles
from app.calc import Line, dec
from app.main import app
from tests.web_client import FormClient

SVG = (b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 100">'
       b'<circle cx="50" cy="50" r="45" fill="#0a5bd3"/></svg>')


def _image(mode: str, fmt: str, size=(600, 200)) -> bytes:
    color = {"RGBA": (10, 91, 211, 128), "CMYK": (200, 60, 0, 0), "RGB": (10, 91, 211)}[mode]
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, fmt)
    return buf.getvalue()


@pytest.fixture
def company(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    p = profiles.create("Logo s.r.o.", "logo")
    token = db.use(p.path)
    db.save_settings({"company_ico": "12345678", "iban": "SK3112000000198742637541"})
    yield p
    db.release(token)


def test_prepare_normalises_raster_images():
    mime, data = logo.prepare(_image("RGBA", "PNG", (2400, 800)))
    img = Image.open(io.BytesIO(data))
    assert mime == "image/png" and img.mode == "RGBA" and img.size == (1200, 400)

    mime, data = logo.prepare(_image("CMYK", "JPEG"))
    assert mime == "image/jpeg" and Image.open(io.BytesIO(data)).mode == "RGB"

    mime, data = logo.prepare(_image("RGB", "PNG", (300, 100)))
    assert mime == "image/png" and Image.open(io.BytesIO(data)).size == (300, 100)  # never scaled up


def test_prepare_rejects():
    assert logo.prepare(SVG) == ("image/svg+xml", SVG)
    with pytest.raises(ValueError, match="500 kB"):
        logo.prepare(b"\x89PNG" + b"0" * logo.MAX_BYTES)
    with pytest.raises(ValueError, match="nie je obrázok"):
        logo.prepare(b"hello")
    with pytest.raises(ValueError, match="PNG, JPG alebo SVG"):
        logo.prepare(_image("RGB", "GIF"))
    for bad in (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
                b'<svg xmlns="http://www.w3.org/2000/svg"><image href="https://example.com/x.png"/></svg>',
                b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>',
                b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]><svg>&x;</svg>'):
        with pytest.raises(ValueError):
            logo.prepare(bad)


def _invoice() -> int:
    with db.tx() as c:
        pid = c.execute("INSERT INTO partners (name, city) VALUES ('Odberateľ', 'Košice')").lastrowid
    header = {"partner_id": pid, "number": invoices.next_number(db.get_settings()["number_format"]),
              "issue_date": "2026-12-20", "delivery_date": "2026-12-20", "due_date": "2027-01-03",
              "variable_symbol": "", "constant_symbol": "", "buyer_reference": "", "order_reference": "",
              "currency": "EUR", "note": "", "footer_note": ""}
    return invoices.save(None, header, [Line("Práca", dec("1"), "ks", dec("100"), dec("23"))], True)


def _images(data: bytes) -> list:
    page = pypdf.PdfReader(io.BytesIO(data)).pages[0]
    xobjects = page["/Resources"].get("/XObject") or {}
    return [x.get_object() for x in xobjects.values() if x.get_object().get("/Subtype") == "/Image"]


def test_upload_show_in_pdf_and_delete(company):
    client = FormClient(app)
    assert client.get("/p/logo/nastavenia/logo").status_code == 404
    assert "Bez loga" in client.get("/p/logo/nastavenia").text

    r = client.post("/p/logo/nastavenia/logo", files={"file": ("logo.png", _image("RGBA", "PNG"), "image/png")},
                    follow_redirects=False)
    assert r.status_code == 303 and "Logo%20bolo%20ulo" in r.headers["location"]
    r = client.get("/p/logo/nastavenia/logo")
    assert r.headers["content-type"] == "image/png" and "default-src 'none'" in r.headers["content-security-policy"]
    assert "/p/logo/nastavenia/logo?v=" in client.get("/p/logo/nastavenia").text

    inv_id = _invoice()
    assert 'class="logo" src="data:image/png;base64,' in client.get(f"/p/logo/faktury/{inv_id}/nahlad").text
    (img,) = _images(client.get(f"/p/logo/faktury/{inv_id}/pdf").content)
    assert img["/SMask"] is not None  # transparency kept (allowed in PDF/A-3)
    assert img.get("/Interpolate", False) != True  # noqa: E712 – PDF/A-3b 6.2.8-3

    r = client.post("/p/logo/nastavenia/logo", files={"file": ("x.txt", b"nope")})
    assert "nie je obr" in r.text and logo.get()[0] == "image/png"  # the old logo stays

    client.post("/p/logo/nastavenia/logo/zmazat")
    assert logo.get() is None and client.get("/p/logo/nastavenia/logo").status_code == 404
    assert _images(pdf.build(invoices.load(inv_id))) == []


def test_svg_logo_in_pdf(company):
    logo.save(SVG)
    data = pdf.build(invoices.load(_invoice()))
    assert data.startswith(b"%PDF") and "data:image/svg+xml;base64," in pdf.render_html(invoices.load(1))


def test_logo_travels_with_export_and_import(company):
    logo.save(_image("RGB", "JPEG"))
    data = profiles.export_bytes("logo")
    copy = profiles.import_bytes(data, "kopia.sqlite")
    token = db.use(copy.path)
    try:
        assert logo.get()[0] == "image/jpeg"
    finally:
        db.release(token)


def test_database_with_payments_gains_logo_storage(tmp_path, monkeypatch):
    path = tmp_path / "firma.sqlite"
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRATIONS", db.MIGRATIONS[:4])
        db.init(path, cache=False)
    db.init(path)
    token = db.use(path)
    try:
        logo.save(SVG)
        assert logo.get()[1] == SVG
        with db.tx() as c:
            assert c.execute("SELECT count(*) FROM invoice_payments").fetchone()[0] == 0
    finally:
        db.release(token)
