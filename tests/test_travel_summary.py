import io
import re
import shutil
import subprocess
import zipfile
from decimal import Decimal as D

import pypdf
import pytest
from lxml import etree, html

from app import db, pdf, travel, travel_export, xlsx
from app.main import app
from tests.test_travel import add, by_car, car, firm, form, full_statement, jana, peter  # noqa: F401 (fixtures)
from tests.web_client import FormClient


@pytest.fixture
def client(firm):
    with FormClient(app, base_url="http://127.0.0.1") as found:
        yield found


def text_of(data):
    reader = pypdf.PdfReader(io.BytesIO(data))
    return len(reader.pages), re.sub(r"\s+", " ", " ".join(p.extract_text() for p in reader.pages))


def sheets(data):
    """Name of the sheet: rows of texts and numbers"""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        names = [s.get("name") for s in etree.fromstring(z.read("xl/workbook.xml")).iter("{*}sheet")]
        return {name: [["".join(c.itertext()) for c in row] for row in etree.fromstring(z.read(f"xl/worksheets/sheet{n}.xml")).iter("{*}row")]
                for n, name in enumerate(names, 1)}


def euro(value):
    return f"{value:.2f}".replace(".", ",")


def test_summary_says_what_everybody_gets(jana, peter, car, tmp_path):
    full_statement(jana, peter, car)
    travel.save(None, form(peter, starts_at="2026-12-15T08:00", ends_at="2026-12-15T16:00"))
    month = travel.whole_month("2026-12")
    data = pdf.build_travel_summary(month, db.supplier_snapshot(db.get_settings()))
    pages, text = text_of(data)
    assert pages == 1 and "december 2026" in text and "Predbežný súhrn" in text and "cesty-priloha-2026-12.xlsx" in text
    assert len(month.statements) == 2 and sum(s.total for s in month.statements) == month.total == month.sum("total")
    for s in month.statements:
        assert s.person["name"] in text and euro(s.total) in text
    assert euro(month.total) in text
    if verapdf := shutil.which("verapdf"):
        (tmp_path / "suhrn.pdf").write_bytes(data)
        run = subprocess.run([verapdf, "-f", "ua1", "--format", "text", str(tmp_path / "suhrn.pdf")], capture_output=True, text=True, timeout=120)
        assert run.stdout.startswith("PASS"), run.stdout + run.stderr


def test_twenty_five_people_fit_on_one_page(firm):
    for n in range(25):
        person = travel.save_person(None, {"name": f"Zamestnanec Vymyslený {n}", "role": "employee", "iban": "SK3112000000198742637541"})
        travel.save(None, form(person))
    travel.close("2026-11")
    assert text_of(pdf.build_travel_summary(travel.whole_month("2026-12"), db.supplier_snapshot(db.get_settings())))[0] == 1


def test_attachment_agrees_with_the_summary(jana, peter, car):
    full_statement(jana, peter, car)
    travel.save(None, form(peter, starts_at="2026-12-15T08:00", ends_at="2026-12-15T16:00", destination="Martin"))
    found = sheets(travel_export.export("2026-12"))
    assert list(found) == ["Súhrn", "Cesty", "Stravné", "Doklady"]
    statements = {s.person["name"]: s for s in travel.statements("2026-12")}
    summary = {row[1]: row for row in found["Súhrn"][1:-1]}
    for name, s in statements.items():
        assert D(summary[name][-1]) == s.total
        mine = [r for r in found["Cesty"][1:] if r[1] == name]
        assert sum(D(r[found["Cesty"][0].index("Spolu")]) for r in mine) == s.total and len(mine) == len(s.shares)
        assert sum(D(r[8]) + D(r[9]) for r in found["Stravné"][1:] if r[1] == name) == s.meals
    assert D(found["Súhrn"][-1][-1]) == sum(s.total for s in statements.values())
    assert [r[0] for r in found["Cesty"][1:]] == ["1", "1", "2"]
    [document] = found["Doklady"][1:]
    assert document[0] == "1" and document[4:8] == ["garáž", "5.00", "Jana Vymyslená", "áno"]
    by_name = {r[1]: r for r in found["Cesty"][1:3]}
    assert by_name["Jana Vymyslená"][10] == "200" and by_name["Peter Testovací"][10] == ""


def test_downloads(client, jana):
    travel.save(None, form(jana))
    base = "/p/firma/cesty"
    assert client.get(f"{base}/suhrn/2026-12").content.startswith(b"%PDF")
    details = client.get(f"{base}/suhrn/2026-12/priloha")
    assert details.headers["content-type"] == xlsx.MIME and "cesty-priloha-2026-12.xlsx" in details.headers["content-disposition"]
    for path in ("2026-11", "2026-11/priloha", "x"):
        assert client.get(f"{base}/suhrn/{path}").status_code == 404
    page = client.get(f"{base}?year=2026").text
    assert "/cesty/suhrn/2026-12/priloha" in page and "/cesty/suhrn/2026-11" not in page


def test_filter_by_person(client, jana, peter, car):
    travel.save_person(None, {"name": "Eva Bezcesty", "role": "employee"})
    travel.save(None, by_car(car, jana, peter))
    travel.save(None, form(jana, starts_at="2026-03-10T08:00", ends_at="2026-03-10T16:00", destination="Martin"))
    travel.save(None, form(peter, starts_at="2025-12-10T08:00", ends_at="2025-12-10T16:00"))

    def page(query):
        found = html.fromstring(client.get(f"/p/firma/cesty?{query}").text)
        return found, [o.text for o in found.xpath("//select[@name='osoba']/option")], found.xpath("//select[@name='osoba']/option[@selected]/text()")
    assert page("year=2026")[1:] == (["Všetky osoby", "Jana Vymyslená", "Peter Testovací"], [])
    found, _, selected = page(f"year=2026&osoba={peter}")
    assert selected == ["Peter Testovací"] and "Martin" not in found.text_content()
    [month] = [m for m in travel.in_year("2026", peter) if m.trips]
    everybody = travel.whole_month("2026-12")
    assert month.total == D("9.80") < everybody.total and month.km == 0 and everybody.km == 200  # the car is not his
    assert [s.person["id"] for s in month.statements] == [peter]
    assert page(f"year=2025&osoba={jana}")[1:] == (["Všetky osoby", "Peter Testovací"], [])  # no trips in that year
