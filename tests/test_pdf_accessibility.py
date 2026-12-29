"""Invoices are tagged PDFs for screen readers: PDF/UA-1 together with PDF/A-3a."""

import io
import shutil
import subprocess
from decimal import Decimal

import pypdf
import pytest
from lxml import etree
from PIL import Image

from app import calc, db, invoices, logo, pdf, profiles, vat

VERAPDF = shutil.which("verapdf")
SVG_LOGO = (b'<svg xmlns="http://www.w3.org/2000/svg" width="80" height="20">'
            b'<rect width="80" height="20" fill="#06c"/><text x="4" y="14" font-size="10">Firma</text></svg>')


@pytest.fixture
def company(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    token = db.use(profiles.create("Moja Firma s.r.o.", "ua-test").path)
    try:
        db.save_settings({
            "company_name": "Moja Firma s.r.o.", "company_street": "Hlavná 1", "company_city": "Bratislava",
            "company_zip": "811 01", "company_ico": "12345678", "company_dic": "2020123456",
            "company_ic_dph": "SK2020123456", "company_email": "faktury@firma.sk", "issued_by": "Test Testovací",
            "iban": "SK31 1200 0000 1987 4263 7541", "bic": "SUBASKBX",
        })
        with db.tx() as c:
            c.execute("INSERT INTO partners (name, street, city, zip, country, ico, ic_dph) VALUES "
                      "('Muster GmbH', 'Musterstraße 1', 'Wien', '1010', 'AT', 'FN123456a', 'ATU12345678')")
        yield
    finally:
        db.release(token)


def _invoice(lines=2, **header):
    h = invoices.defaults_for_new(db.get_settings(), 1) | {"vat_regime": vat.DOMESTIC} | header
    rates = ("23", "5") if h["vat_regime"] == vat.DOMESTIC else ("0", "0")
    return invoices.load(invoices.save(None, h, [
        calc.Line(f"Položka {i}\nnovember 2026", Decimal("2"), "ks", Decimal("10"), Decimal(rates[i % 2]))
        for i in range(lines)], True))


def _png_logo():
    out = io.BytesIO()
    Image.new("RGBA", (200, 60), (0, 80, 200, 128)).save(out, "PNG")
    return out.getvalue()


def _elements(node):
    """Structure elements below the node in reading order."""
    kids = node.get("/K", [])
    for kid in kids if isinstance(kids, list) else [kids]:
        kid = kid.get_object()
        if isinstance(kid, dict) and "/S" in kid:
            yield kid
            yield from _elements(kid)


def _structure(data):
    root = pypdf.PdfReader(io.BytesIO(data)).trailer["/Root"]
    return root, list(_elements(root["/StructTreeRoot"]))


def test_metadata_declares_both_standards(company):
    root, _ = _structure(pdf.build(_invoice()))
    xmp = etree.fromstring(root["/Metadata"].get_data())
    assert xmp.findtext(".//{http://www.aiim.org/pdfua/ns/id/}part") == "1"
    assert xmp.xpath("//@*[namespace-uri()='http://www.aiim.org/pdfa/ns/id/']") == ["3", "A"]
    assert root["/Lang"] == "sk"
    assert root["/MarkInfo"]["/Marked"] and root["/ViewerPreferences"]["/DisplayDocTitle"]


def test_language_is_declared_for_screen_readers(company):
    root, elements = _structure(pdf.build(_invoice(pdf_language="de")))
    assert root["/Lang"] == "de"
    assert [e["/Alt"] for e in elements if e["/S"] == "/Figure"] == ["Europäischer QR-Code (EPC) mit Zahlungsdaten"]


def test_structure_has_headings_alt_texts_and_table_headers(company):
    logo.save(_png_logo())
    _, elements = _structure(pdf.build(_invoice()))
    assert [e["/S"] for e in elements if e["/S"].startswith("/H")] == ["/H1", "/H2", "/H2"]
    assert [e["/Alt"] for e in elements if e["/S"] == "/Figure"] == [
        "Moja Firma s.r.o.", "Európsky QR kód (EPC) s platobnými údajmi"]
    ids = {e["/ID"] for e in elements if e["/S"] == "/TH"}
    cells = [e for e in elements if e["/S"] == "/TD"]
    assert cells and all(e["/A"]["/Headers"] and set(e["/A"]["/Headers"]) <= ids for e in cells)


@pytest.mark.skipif(not VERAPDF, reason="veraPDF is not installed")
def test_verapdf(company, tmp_path):
    cases = {
        "one-page": (None, {}),
        "more-pages": (_png_logo(), {"lines": 60, "advance_amount": "50", "note": "Poznámka\nk faktúre",
                                     "footer_note": "Ďakujeme", "order_reference": "OBJ-1"}),
        "by-square": (None, {"qr_code": "by_square"}),
        "without-vat": (SVG_LOGO, {"vat_regime": vat.EU_SERVICES}),
        "german": (None, {"pdf_language": "de"}),
        "english": (None, {"pdf_language": "en"}),
    }
    files = []
    for name, (image, options) in cases.items():
        if image:
            logo.save(image)
        files.append(tmp_path / f"{name}.pdf")
        files[-1].write_bytes(pdf.build(_invoice(**options)))
    assert len(pypdf.PdfReader(files[1]).pages) > 1
    for flavour in ("ua1", "3a"):
        run = subprocess.run([VERAPDF, "-f", flavour, "--format", "text", *map(str, files)],
                             capture_output=True, text=True, timeout=120)
        results = [line for line in run.stdout.splitlines() if line.startswith(("PASS", "FAIL"))]
        assert len(results) == len(files) and all(r.startswith("PASS") for r in results), run.stdout + run.stderr
