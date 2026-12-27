"""UBL 2.1 invoice following Peppol BIS Billing 3.0 (EN 16931).

The XML is generated locally, attached to the e-mail and embedded in the PDF.
app/peppol_invoices.py sends it to the Peppol network when the user asks for it.
"""

from __future__ import annotations

from decimal import Decimal

from lxml import etree

from . import vat
from .calc import fmt_num
from .invoices import InvoiceView

NS_INV = "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
NS_CAC = "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
NS_CBC = "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
NSMAP = {None: NS_INV, "cac": NS_CAC, "cbc": NS_CBC}

CUSTOMIZATION_ID = "urn:cen.eu:en16931:2017#compliant#urn:fdc:peppol.eu:2017:poacc:billing:3.0"
PROFILE_ID = "urn:fdc:peppol.eu:2017:poacc:billing:01:1.0"
SK_DIC_SCHEME = "0245"   # Peppol EAS code for Slovak DIČ

# Peppol EAS codes for VAT numbers, keyed by the VAT number's country prefix.
# "EM" (e-mail) is no longer in the Peppol EAS codelist (PEPPOL-EN16931-CL008).
VAT_SCHEMES = {
    "AD": "9922", "AL": "9923", "AT": "9914", "BA": "9924", "BE": "9925", "BG": "9926",
    "CH": "9927", "CY": "9928", "CZ": "9929", "DE": "9930", "EE": "9931", "EL": "9933",
    "ES": "9920", "FR": "9957", "GB": "9932", "GR": "9933", "HR": "9934", "HU": "9910",
    "IE": "9935", "IT": "0211", "LI": "9936", "LT": "9937", "LU": "9938", "LV": "9939",
    "MC": "9940", "ME": "9941", "MK": "9942", "MT": "9943", "NL": "9944", "PL": "9945",
    "PT": "9946", "RO": "9947", "RS": "9948", "SI": "9949", "SK": "9950", "SM": "9951",
    "TR": "9952", "VA": "9953", "XI": "9932",
}


def _cac(parent, tag):
    return etree.SubElement(parent, f"{{{NS_CAC}}}{tag}")


def _cbc(parent, tag, text, **attrs):
    if text is None or text == "":
        return None
    el = etree.SubElement(parent, f"{{{NS_CBC}}}{tag}", **attrs)
    el.text = str(text)
    return el


def _amt(parent, tag, value: Decimal, currency: str):
    return _cbc(parent, tag, f"{value:.2f}", currencyID=currency)


def _digits(s: str) -> str:
    return "".join(ch for ch in s or "" if ch.isalnum())


def _not_vat_payer(inv: InvoiceView) -> bool:
    """Everything is outside the scope of VAT. Category O forbids VAT numbers of both parties and rates."""
    return (not inv.without_vat and not _digits(inv.supplier.get("company_ic_dph", ""))
            and not any(ln.vat_rate for ln in inv.totals.lines))


def _tax_category(inv: InvoiceView, rate: Decimal) -> tuple[str, str | None, str | None]:
    """(category code, exemption reason code, exemption reason)."""
    if inv.without_vat:
        regime = vat.REGIMES[inv.vat_regime]
        return regime.category, regime.reason_code, inv.vat_text
    if rate > 0:
        return "S", None, None
    if _not_vat_payer(inv):
        return "O", "VATEX-EU-O", "Dodávateľ nie je platiteľom DPH"
    return "E", None, "Oslobodené od DPH"


def _endpoint(p: dict) -> tuple[str, str] | None:
    """(identifier, Peppol EAS code) of a party, None if it has no supported identifier."""
    dic = _digits(p.get("dic", ""))
    vat = _digits(p.get("ic_dph", "")).upper()
    if dic and (p.get("country") or "SK").upper() == "SK":
        return dic, SK_DIC_SCHEME
    if vat[:2] in VAT_SCHEMES:
        return vat, VAT_SCHEMES[vat[:2]]
    return None


def _supplier(inv: InvoiceView) -> dict:
    return {k.removeprefix("company_"): v for k, v in inv.supplier.items()}


def participants(inv: InvoiceView) -> tuple[str, str]:
    """Peppol IDs of the supplier and the buyer, empty when unknown."""
    found = (_endpoint(_supplier(inv)), _endpoint(inv.buyer))
    return tuple(f"{e[1]}:{e[0]}" if e else "" for e in found)


def parties_without_endpoint(inv: InvoiceView) -> list[str]:
    """Which of "supplier" and "buyer" lack an electronic address required by Peppol."""
    return [role for role, p in (("supplier", _supplier(inv)), ("buyer", inv.buyer)) if not _endpoint(p)]


def _party(parent, p: dict, *, is_supplier: bool, vat_number: bool = True):
    party = _cac(parent, "Party")
    country = vat.iso_country(p.get("country"))
    # Without an identifier with a Peppol scheme validation reports CL008 and
    # parties_without_endpoint() explains it to the user.
    value, scheme = _endpoint(p) or (p.get("email") or _digits(p.get("ico", "")) or "0", "EM")
    _cbc(party, "EndpointID", value, schemeID=scheme)

    name = _cac(party, "PartyName")
    _cbc(name, "Name", p.get("name"))

    addr = _cac(party, "PostalAddress")
    _cbc(addr, "StreetName", p.get("street"))
    _cbc(addr, "CityName", p.get("city"))
    _cbc(addr, "PostalZone", (p.get("zip") or "").replace(" ", ""))
    c = _cac(addr, "Country")
    _cbc(c, "IdentificationCode", country)

    ic_dph = _digits(p.get("ic_dph", "")).upper()
    if ic_dph and vat_number:
        ts = _cac(party, "PartyTaxScheme")
        _cbc(ts, "CompanyID", ic_dph)
        _cbc(_cac(ts, "TaxScheme"), "ID", "VAT")

    le = _cac(party, "PartyLegalEntity")
    _cbc(le, "RegistrationName", p.get("name"))
    _cbc(le, "CompanyID", _digits(p.get("ico", "")))
    if is_supplier:
        _cbc(le, "CompanyLegalForm", p.get("register"))

    if is_supplier and (p.get("email") or p.get("phone")):
        contact = _cac(party, "Contact")
        _cbc(contact, "Telephone", p.get("phone"))
        _cbc(contact, "ElectronicMail", p.get("email"))
    return party


def build(inv: InvoiceView) -> bytes:
    """XML of the invoice; after it left to the Peppol network always the one that was sent."""
    return inv.peppol.xml if inv.locked else _build(inv)


def _build(inv: InvoiceView) -> bytes:
    cur = inv.currency
    s = _supplier(inv)
    b = inv.buyer
    t = inv.totals

    root = etree.Element(f"{{{NS_INV}}}Invoice", nsmap=NSMAP)
    _cbc(root, "CustomizationID", CUSTOMIZATION_ID)
    _cbc(root, "ProfileID", PROFILE_ID)
    _cbc(root, "ID", inv.number)
    _cbc(root, "IssueDate", inv.issue_date)
    _cbc(root, "DueDate", inv.due_date)
    _cbc(root, "InvoiceTypeCode", "380")
    _cbc(root, "Note", inv.note)
    _cbc(root, "DocumentCurrencyCode", cur)
    # Peppol requires BuyerReference or OrderReference; fall back to invoice number.
    if inv.buyer_reference or not inv.order_reference:
        _cbc(root, "BuyerReference", inv.buyer_reference or inv.number)
    if inv.order_reference:
        _cbc(_cac(root, "OrderReference"), "ID", inv.order_reference)

    _party(_cac(root, "AccountingSupplierParty"), s, is_supplier=True)
    _party(_cac(root, "AccountingCustomerParty"), b, is_supplier=False,
           vat_number=not _not_vat_payer(inv))

    delivery = _cac(root, "Delivery")
    _cbc(delivery, "ActualDeliveryDate", inv.delivery_date)
    if inv.vat_regime == vat.EU_GOODS:   # BR-IC-12: country the goods went to
        address = _cac(_cac(delivery, "DeliveryLocation"), "Address")
        _cbc(_cac(address, "Country"), "IdentificationCode", vat.iso_country(b.get("country")))

    if inv.supplier.get("iban"):
        pm = _cac(root, "PaymentMeans")
        _cbc(pm, "PaymentMeansCode", "30", name="Prevodný príkaz")
        _cbc(pm, "PaymentID", inv.variable_symbol or inv.number)
        acc = _cac(pm, "PayeeFinancialAccount")
        _cbc(acc, "ID", inv.supplier["iban"].replace(" ", "").upper())
        _cbc(acc, "Name", inv.supplier.get("company_name"))
        if inv.supplier.get("bic"):
            _cbc(_cac(acc, "FinancialInstitutionBranch"), "ID", inv.supplier["bic"].replace(" ", ""))

    tt = _cac(root, "TaxTotal")
    _amt(tt, "TaxAmount", t.vat, cur)
    for g in t.groups:
        sub = _cac(tt, "TaxSubtotal")
        _amt(sub, "TaxableAmount", g.base, cur)
        _amt(sub, "TaxAmount", g.vat, cur)
        cat = _cac(sub, "TaxCategory")
        code, reason_code, reason = _tax_category(inv, g.rate)
        _cbc(cat, "ID", code)
        if code != "O":
            _cbc(cat, "Percent", fmt_num(g.rate).replace(",", "."))
        _cbc(cat, "TaxExemptionReasonCode", reason_code)
        _cbc(cat, "TaxExemptionReason", reason)
        _cbc(_cac(cat, "TaxScheme"), "ID", "VAT")

    lmt = _cac(root, "LegalMonetaryTotal")
    _amt(lmt, "LineExtensionAmount", t.net, cur)
    _amt(lmt, "TaxExclusiveAmount", t.net, cur)
    _amt(lmt, "TaxInclusiveAmount", t.gross, cur)
    if inv.advance_amount:
        _amt(lmt, "PrepaidAmount", inv.advance_amount, cur)
    _amt(lmt, "PayableAmount", inv.payable, cur)

    for i, ln in enumerate(t.lines, 1):
        il = _cac(root, "InvoiceLine")
        _cbc(il, "ID", i)
        _cbc(il, "InvoicedQuantity", format(ln.quantity.normalize(), "f"), unitCode=ln.unit_code)
        _amt(il, "LineExtensionAmount", ln.net, cur)
        item = _cac(il, "Item")
        if "\n" in ln.description:   # UBL order: Description before Name
            _cbc(item, "Description", ln.description)
        _cbc(item, "Name", ln.description.splitlines()[0][:200] if ln.description else "-")
        cat = _cac(item, "ClassifiedTaxCategory")
        code, *_ = _tax_category(inv, ln.vat_rate)
        _cbc(cat, "ID", code)
        if code != "O":
            _cbc(cat, "Percent", fmt_num(ln.vat_rate).replace(",", "."))
        _cbc(_cac(cat, "TaxScheme"), "ID", "VAT")
        price = _cac(il, "Price")
        _cbc(price, "PriceAmount", format(ln.unit_price.normalize(), "f"), currencyID=cur)

    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)
