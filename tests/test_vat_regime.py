"""Invoices without VAT for VAT payers in other EU member states."""

import io
import json
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import pypdf
import pytest
from lxml import etree, html

from app import calc, db, invoices, pdf, profiles, ubl, validate, vat
from app.main import app
from tests.web_client import FormClient

P = "/p/eu-test"
NS = {"cbc": ubl.NS_CBC, "cac": ubl.NS_CAC}
AUSTRIA = {"name": "Muster GmbH", "street": "Musterstraße 1", "city": "Wien", "zip": "1010",
           "country": "AT", "ico": "FN123456a", "ic_dph": "ATU12345678"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    token = db.use(profiles.create("Moja Firma s.r.o.", "eu-test").path)
    try:
        db.save_settings({
            "company_name": "Moja Firma s.r.o.", "company_street": "Hlavná 1", "company_city": "Bratislava",
            "company_zip": "811 01", "company_ico": "12345678", "company_dic": "2020123456",
            "company_ic_dph": "SK2020123456", "iban": "SK31 1200 0000 1987 4263 7541",
        })
        client = FormClient(app)
        client.post(P + "/partneri/novy", data=AUSTRIA)
        yield client
    finally:
        db.release(token)


def _partner(**changes):
    with db.tx() as c:
        c.execute(f"UPDATE partners SET {', '.join(f'{k} = ?' for k in changes)}", list(changes.values()))


def _save(regime, *, rate="0", invoice_id=None, refresh=True, **header):
    h = invoices.defaults_for_new(db.get_settings(), 1) | {"vat_regime": regime} | header
    lines = [calc.Line("Konzultácie", Decimal("3"), "hod", Decimal("33.335"), Decimal(rate)),
             calc.Line("Licencia", Decimal("1"), "ks", Decimal("100"), Decimal(rate))]
    return invoices.load(invoices.save(invoice_id, h, lines, refresh))


def _pdf_text(inv):
    pages = pypdf.PdfReader(io.BytesIO(pdf.build(inv))).pages
    return " ".join(" ".join(p.extract_text() for p in pages).split())


def _form(**changes):
    return {"partner_id": "1", "number": "EU-1", "issue_date": "2026-12-20", "delivery_date": "2026-12-19",
            "due_date": "2027-01-03", "desc": "Práca", "qty": "1", "unit": "hod", "price": "100",
            "vat": "0"} | changes


@pytest.mark.parametrize("country,ic_dph", [("AT", "ATU12345678"), ("CZ", "CZ12345678")])
@pytest.mark.parametrize("regime,category,code", [
    (vat.EU_SERVICES, "AE", "VATEX-EU-AE"), (vat.EU_GOODS, "K", "VATEX-EU-IC"),
])
def test_xml_category_passes_validation(client, regime, category, code, country, ic_dph):
    _partner(country=country, ic_dph=ic_dph)
    inv = _save(regime, advance_amount="50")
    assert inv.totals.vat == 0 and inv.totals.gross == inv.totals.net == Decimal("200.01")
    xml = ubl.build(inv)
    root = etree.fromstring(xml)
    (cat,) = root.findall("cac:TaxTotal/cac:TaxSubtotal/cac:TaxCategory", NS)
    assert cat.findtext("cbc:ID", namespaces=NS) == category
    assert cat.findtext("cbc:TaxExemptionReasonCode", namespaces=NS) == code
    assert {e.text for e in root.findall(".//cac:ClassifiedTaxCategory/cbc:ID", NS)} == {category}
    res = validate.validate(xml)
    assert res.ok and not res.warnings, [(i.rule, i.message) for i in res.errors + res.warnings]


@pytest.mark.parametrize("country", ["EL", "GR"])
def test_greek_buyer(client, country):
    _partner(country=country, ic_dph="EL123456783")
    xml = ubl.build(_save(vat.EU_GOODS))
    countries = etree.fromstring(xml).findall(".//cac:Country/cbc:IdentificationCode", NS)
    assert [c.text for c in countries] == ["SK", "GR", "GR"]
    # The text of BR-CO-09 allows the prefix EL, but its list of countries lacks it (EN 16931 1.3.17).
    assert {i.rule for i in validate.validate(xml).errors} <= {"BR-CO-09"}


@pytest.mark.parametrize("regime,text", [
    (vat.EU_SERVICES, "Prenesenie daňovej povinnosti / Reverse charge / Steuerschuldnerschaft"),
    (vat.EU_GOODS, "Dodanie je oslobodené od dane (čl. 138 ods. 1 smernice 2006/112/ES)"),
])
def test_pdf_has_statement_and_no_vat(client, regime, text):
    page = _pdf_text(_save(regime, advance_amount="50"))
    assert text in page and "SK2020123456" in page and "ATU12345678" in page
    assert "Základ dane" in page and "150,01" in page
    assert "DPH" not in page.replace("IČ DPH", "") and "%" not in page


def test_domestic_invoice_is_unchanged(client):
    inv = _save(vat.DOMESTIC, rate="23")
    page = _pdf_text(inv)
    assert inv.vat_text == "" and "Spolu bez DPH" in page and "DPH (23 %)" in page
    assert "daňovej povinnosti" not in page
    assert b"TaxExemptionReason" not in ubl.build(inv) and b"DeliveryLocation" not in ubl.build(inv)


@pytest.mark.parametrize("partner,settings,rate,message", [
    ({"ic_dph": ""}, {}, "0", "IČ DPH z iného"),
    ({"ic_dph": "SK2021987654"}, {}, "0", "IČ DPH z iného"),
    ({"ic_dph": "CHE123456789"}, {}, "0", "IČ DPH z iného"),
    ({"country": "SK"}, {}, "0", "krajinu v EÚ"),
    ({"country": "US"}, {}, "0", "krajinu v EÚ"),
    ({}, {"company_ic_dph": ""}, "0", "tvojej firme"),
    ({}, {}, "23", "0 %"),
])
def test_eu_regime_is_refused(client, partner, settings, rate, message):
    if partner:
        _partner(**partner)
    db.save_settings(settings)
    with pytest.raises(ValueError, match=message):
        _save(vat.EU_SERVICES, rate=rate)
    assert not invoices.list_all()


def test_statement_can_be_edited_but_not_dropped(client):
    inv = _save(vat.EU_SERVICES, vat_text="§ 15 – prenesenie daňovej povinnosti")
    assert inv.vat_text == "§ 15 – prenesenie daňovej povinnosti"
    with pytest.raises(ValueError, match="Povinný text"):
        _save(vat.EU_GOODS, invoice_id=inv.id, vat_text=inv.vat_text)
    # the automatic text follows the regime
    services = _save(vat.EU_SERVICES, invoice_id=inv.id)
    goods = _save(vat.EU_GOODS, invoice_id=inv.id, vat_text=services.vat_text)
    assert "oslobodené od dane" in goods.vat_text
    assert _save(vat.DOMESTIC, invoice_id=inv.id, vat_text=goods.vat_text).vat_text == ""


def test_old_invoice_without_regime_can_be_corrected(client):
    _partner(ic_dph="")
    inv = _save(vat.DOMESTIC)
    _partner(ic_dph="ATU12345678")
    with pytest.raises(ValueError, match="zaškrtni"):  # the stored buyer has no VAT number
        _save(vat.EU_SERVICES, invoice_id=inv.id, refresh=False)
    assert "tuzemský režim" not in client.get(f"{P}/faktury/{inv.id}").text

    _save(vat.DOMESTIC, invoice_id=inv.id)
    assert "tuzemský režim" in client.get(f"{P}/faktury/{inv.id}").text
    _save(vat.EU_SERVICES, invoice_id=inv.id, refresh=False)
    page = client.get(f"{P}/faktury/{inv.id}").text
    assert "tuzemský režim" not in page and "XML je platné" in page


def _selected(page):
    form = html.fromstring(page.text).get_element_by_id("invoice-form")
    return form.fields["vat_regime"], form.fields["vat_text"]


def test_form_suggests_saves_and_copies_regime(client):
    assert _selected(client.get(P + "/faktury/nova")) == (vat.DOMESTIC, "")
    assert _selected(client.get(P + "/faktury/nova?partner_id=1")) == (vat.EU_SERVICES, "")

    text = "Prenesenie daňovej povinnosti podľa § 15"
    bad = client.post(P + "/faktury/nova", data=_form(vat_regime=vat.EU_GOODS, vat_text=text))
    assert "Povinný text musí" in bad.text and _selected(bad) == (vat.EU_GOODS, text)

    r = client.post(P + "/faktury/nova", data=_form(vat_regime=vat.EU_SERVICES, vat_text=text),
                    follow_redirects=False)
    assert r.status_code == 303
    assert _selected(client.get(P + "/faktury/1/upravit")) == (vat.EU_SERVICES, text)
    assert _selected(client.get(P + "/faktury/nova?kopia=1")) == (vat.EU_SERVICES, text)
    bad = client.post(P + "/faktury/nova", data=_form(number="EU-2", vat_regime="iny"))
    assert "Neznámy režim DPH" in bad.text


def test_migration_keeps_invoices_domestic(tmp_path, monkeypatch):
    path = tmp_path / "old.sqlite"
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRATIONS", db.MIGRATIONS[:6])
        db.init(path, cache=False)
    c = db.connect(path)
    c.execute("INSERT INTO invoices (number, buyer_json, supplier_json, issue_date, delivery_date, due_date) "
              "VALUES ('1', '{}', '{}', '2026-01-05', '2026-01-05', '2026-01-19')")
    c.commit()
    c.close()
    db.init(path, cache=False)
    c = db.connect(path)
    assert tuple(c.execute("SELECT vat_regime, vat_text FROM invoices").fetchone()) == (vat.DOMESTIC, "")
    c.close()


SCRIPT = """
const regimes = require(process.argv[1]);
const { start, steps } = JSON.parse(require("fs").readFileSync(0, "utf8"));
const field = (props) => Object.assign(new EventTarget(), props);
const choose = (name) => [{ dataset: { regime: { AT: "eu_reverse_charge", SK: "domestic" }[name] } }];
const rates = start.rates.map((value) => (
  { value, dataset: {}, options: ["23", "5", "0"].map((v) => ({ value: v, disabled: false })) }));
const form = {
  regime: field({ value: start.regime, dataset: { defaultRate: "23" } }),
  partner: field({ selectedOptions: choose(start.partner) }), details: {}, hint: {}, rates: () => rates,
};
regimes.bind(form, () => {});
for (const [name, value] of steps) {
  if (name === "partner") form.partner.selectedOptions = choose(value);
  else form.regime.value = value;
  form[name].dispatchEvent(new Event("change"));
}
console.log(JSON.stringify([form.regime.value, rates.map((r) => r.value),
  rates[0].options.filter((o) => !o.disabled).length, form.details.hidden, form.hint.hidden]));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize("start,steps,expected", [
    (("", "domestic", ["23", "5"]), [("partner", "AT")], ["eu_reverse_charge", ["0", "0"], 1, False, True]),
    (("", "domestic", ["23", "5"]), [("partner", "AT"), ("partner", "SK")],
     ["domestic", ["23", "5"], 3, True, True]),
    (("", "domestic", ["23"]), [("partner", "AT"), ("regime", "eu_goods_exempt")],
     ["eu_goods_exempt", ["0"], 1, False, True]),
    (("", "domestic", ["23"]), [("partner", "AT"), ("regime", "domestic")], ["domestic", ["23"], 3, True, False]),
    # an older invoice keeps its regime and only shows the hint
    (("AT", "domestic", ["0"]), [], ["domestic", ["0"], 3, True, False]),
    # a saved invoice in the EU regime has no other rate to return to
    (("AT", "eu_reverse_charge", ["0"]), [("regime", "domestic")], ["domestic", ["23"], 3, True, False]),
])
def test_regime_script(start, steps, expected):
    script = Path(__file__).resolve().parents[1] / "app/static/regime.js"
    data = {"start": dict(zip(("partner", "regime", "rates"), start)), "steps": steps}
    run = subprocess.run(["node", "-e", SCRIPT, str(script)], input=json.dumps(data),
                         capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(run.stdout) == expected
