"""Reading of received UBL invoices and credit notes.

The XML comes from strangers. Documents with a DTD are refused, so there are no entities to expand,
nothing is loaded from the network and every value is checked before use. What is missing or makes no
sense is left empty; only a document without a number, currency or amount to pay is unreadable."""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from functools import cached_property

from lxml import etree

from .calc import UNITS
from .ubl import NS_CAC, NS_CBC, NS_INV, SK_DIC_SCHEME

NS_CREDIT = "urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2"
NS = {"cac": NS_CAC, "cbc": NS_CBC}
TITLES = {"326": "Čiastková faktúra", "383": "Ťarchopis", "384": "Opravná faktúra", "386": "Zálohová faktúra"}
ENCODINGS = ("utf-16", "windows-1250", "windows-1252", "iso-8859-1", "iso-8859-2")
SELF_BILLING = ("261", "389")  # issued by the customer in the name of this company
UNIT_LABELS = {code: label for label, code in UNITS.items()} | {"C62": "ks", "EA": "ks"}
# What Peppol allows in an invoice. Other files are offered as .bin, so that a double click does not run them.
FILE_TYPES = {
    "application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg", "text/csv": ".csv",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.oasis.opendocument.spreadsheet": ".ods", "application/xml": ".xml", "text/xml": ".xml",
}


class UnreadableDocument(ValueError):
    pass


@dataclass
class Party:
    name: str = ""
    street: str = ""
    city: str = ""
    zip: str = ""
    country: str = ""
    ico: str = ""
    dic: str = ""
    ic_dph: str = ""
    email: str = ""
    phone: str = ""
    endpoint: str = ""  # Peppol ID


@dataclass
class Item:
    name: str
    description: str
    quantity: Decimal | None
    unit: str
    price: Decimal | None
    price_quantity: Decimal | None  # the price is for this many units
    vat_rate: Decimal | None
    net: Decimal | None


@dataclass
class Adjustment:
    """Discount or surcharge on the whole document."""
    reason: str
    amount: Decimal  # negative for a discount


@dataclass
class VatGroup:
    rate: Decimal | None
    base: Decimal | None
    vat: Decimal | None
    reason: str


@dataclass
class Account:
    iban: str
    bic: str
    name: str
    reference: str


@dataclass
class File:
    name: str
    mime: str
    description: str
    content: str = field(repr=False)  # base64
    url: str = ""                     # instead of the content

    @cached_property
    def data(self) -> bytes:
        try:
            return base64.b64decode(self.content)
        except (binascii.Error, ValueError):
            return b""

    @property
    def is_pdf(self) -> bool:
        return self.data.startswith(b"%PDF-")


@dataclass
class Document:
    """Amounts are as written in the XML, so they are positive in a usual credit note."""
    credit: bool
    title: str
    number: str
    issue_date: str
    delivery_date: str
    due_date: str
    currency: str
    note: str
    order_reference: str
    buyer_reference: str
    corrects: list[str]
    supplier: Party
    buyer: Party
    accounts: list[Account]
    items: list[Item]
    adjustments: list[Adjustment]
    vat_groups: list[VatGroup]
    net: Decimal | None
    vat: Decimal | None
    gross: Decimal
    prepaid: Decimal | None
    rounding: Decimal | None
    payable: Decimal
    files: list[File]

    @property
    def supplier_pdf(self) -> File | None:
        return next((f for f in self.files if f.is_pdf), None)


def _text(node, path: str) -> str:
    found = node.find(path, NS) if node is not None else None
    return (found.text or "").strip() if found is not None else ""


def _number(node, path: str) -> Decimal | None:
    text = _text(node, path)
    return Decimal(text) if re.fullmatch(r"[+-]?[0-9]{1,15}(\.[0-9]{0,20})?", text) else None


def _date(node, path: str) -> str:
    text = _text(node, path)[:10]  # a time zone may follow
    try:
        return date.fromisoformat(text).isoformat() if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text) else ""
    except ValueError:
        return ""


def _party(node) -> Party:
    endpoint = node.find("cbc:EndpointID", NS) if node is not None else None
    if node is None:
        return Party()
    found = Party(
        name=_text(node, "cac:PartyLegalEntity/cbc:RegistrationName") or _text(node, "cac:PartyName/cbc:Name"),
        street=" ".join(filter(None, (_text(node, "cac:PostalAddress/cbc:StreetName"),
                                      _text(node, "cac:PostalAddress/cbc:AdditionalStreetName")))),
        city=_text(node, "cac:PostalAddress/cbc:CityName"), zip=_text(node, "cac:PostalAddress/cbc:PostalZone"),
        country=_text(node, "cac:PostalAddress/cac:Country/cbc:IdentificationCode"),
        ico=_text(node, "cac:PartyLegalEntity/cbc:CompanyID"),
        email=_text(node, "cac:Contact/cbc:ElectronicMail"), phone=_text(node, "cac:Contact/cbc:Telephone"))
    for scheme in node.findall("cac:PartyTaxScheme", NS):
        if _text(scheme, "cac:TaxScheme/cbc:ID").upper() == "VAT":
            found.ic_dph = _text(scheme, "cbc:CompanyID")
        else:
            found.dic = _text(scheme, "cbc:CompanyID")
    if endpoint is not None and (value := (endpoint.text or "").strip()):
        found.endpoint = f"{endpoint.get('schemeID', '')}:{value}"
        if endpoint.get("schemeID") == SK_DIC_SCHEME:
            found.dic = value
    return found


def _item(node) -> Item:
    quantity = next((q for q in (node.find("cbc:InvoicedQuantity", NS), node.find("cbc:CreditedQuantity", NS))
                     if q is not None), None)
    code = quantity.get("unitCode", "") if quantity is not None else ""
    base = _number(node, "cac:Price/cbc:BaseQuantity")
    return Item(
        name=_text(node, "cac:Item/cbc:Name"), description=_text(node, "cac:Item/cbc:Description"),
        quantity=_number(node, "cbc:InvoicedQuantity") if _text(node, "cbc:InvoicedQuantity")
        else _number(node, "cbc:CreditedQuantity"),
        unit=UNIT_LABELS.get(code, code), price=_number(node, "cac:Price/cbc:PriceAmount"),
        price_quantity=base if base and base != 1 else None,
        vat_rate=_number(node, "cac:Item/cac:ClassifiedTaxCategory/cbc:Percent"),
        net=_number(node, "cbc:LineExtensionAmount"))


def _adjustment(node) -> Adjustment | None:
    amount = _number(node, "cbc:Amount")
    if amount is None:
        return None
    charge = _text(node, "cbc:ChargeIndicator") in ("true", "1")
    return Adjustment(_text(node, "cbc:AllowanceChargeReason") or ("Prirážka" if charge else "Zľava"),
                      amount if charge else -amount)


def safe_filename(name: str, fallback: str) -> str:
    """The last part of the name without characters that file systems and headers cannot hold."""
    name = re.sub(r'[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069<>:"|?*]+', "-", re.split(r"[/\\]", name)[-1])
    return name.strip(". ")[-120:].strip(". ") or fallback


def _file(node, position: int) -> File | None:
    description = _text(node, "cbc:DocumentDescription")
    embedded = node.find("cac:Attachment/cbc:EmbeddedDocumentBinaryObject", NS)
    if embedded is not None and embedded.text:
        mime = embedded.get("mimeCode", "").strip().lower()
        name = safe_filename(embedded.get("filename", ""), f"priloha-{position}")
        extension = FILE_TYPES.get(mime, ".bin")
        if not name.lower().endswith((extension, ".jpeg") if extension == ".jpg" else extension):
            name += extension
        return File(name, mime if mime in FILE_TYPES else "application/octet-stream", description, embedded.text)
    url = _text(node, "cac:Attachment/cac:ExternalReference/cbc:URI")
    return File(description, "", "", "", url) if re.match(r"https?://[^\s]+\Z", url, re.I) else None


def _utf8(xml: bytes) -> bytes:
    """The postman hands the XML over as text, so it is UTF-8 whatever its declaration says.
    An uploaded file may really be in another encoding."""
    try:
        xml.decode("utf-8")
        return xml
    except UnicodeDecodeError:
        pass
    declared = re.match(rb"""<\?xml[^>]*encoding=["']([A-Za-z0-9-]+)""", xml)
    encoding = "utf-16" if xml[:2] in (b"\xff\xfe", b"\xfe\xff") else declared[1].decode().lower() if declared else ""
    try:
        if encoding in ENCODINGS:
            return xml.decode(encoding).encode("utf-8")
    except UnicodeError:
        pass
    raise UnreadableDocument("XML má neznáme kódovanie znakov.")


def _root(xml: bytes) -> etree._Element:
    xml = _utf8(xml)
    if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
        raise UnreadableDocument("XML obsahuje definíciu typu dokumentu (DTD), ktorá v elektronickej faktúre nesmie byť.")
    # huge_tree: a file inside may be over 10 MB; without a DTD the limits have nothing else to protect
    parser = etree.XMLParser(encoding="utf-8", resolve_entities=False, no_network=True, load_dtd=False, huge_tree=True,
                             remove_comments=True, remove_pis=True)
    try:
        return etree.fromstring(xml, parser)
    except etree.XMLSyntaxError as exc:
        raise UnreadableDocument("XML je poškodené.") from exc


def read(xml: bytes) -> Document:
    root = _root(xml)
    credit = root.tag == f"{{{NS_CREDIT}}}CreditNote"
    if not credit and root.tag != f"{{{NS_INV}}}Invoice":
        raise UnreadableDocument("Doklad nie je faktúra ani dobropis.")
    code = _text(root, "cbc:CreditNoteTypeCode" if credit else "cbc:InvoiceTypeCode")
    if code in SELF_BILLING:
        raise UnreadableDocument("Doklad vystavil odberateľ v mene tvojej firmy (samofakturácia), také aplikácia nespracúva.")
    number, currency = _text(root, "cbc:ID"), _text(root, "cbc:DocumentCurrencyCode")
    totals = root.find("cac:LegalMonetaryTotal", NS)
    payable, gross = _number(totals, "cbc:PayableAmount"), _number(totals, "cbc:TaxInclusiveAmount")
    if not number or payable is None or not re.fullmatch(r"[A-Z]{3}", currency):
        raise UnreadableDocument("V doklade chýba číslo, mena alebo suma na úhradu.")
    # the second TaxTotal may be in the accounting currency
    taxes = root.findall("cac:TaxTotal", NS)
    tax = next((t for t in taxes if (a := t.find("cbc:TaxAmount", NS)) is not None and a.get("currencyID") == currency), None)
    means = root.findall("cac:PaymentMeans", NS)
    references = [f for n, node in enumerate(root.findall("cac:AdditionalDocumentReference", NS), 1) if (f := _file(node, n))]
    return Document(
        credit=credit, title="Dobropis" if credit else TITLES.get(code, "Faktúra"), number=number,
        issue_date=_date(root, "cbc:IssueDate"), delivery_date=_date(root, "cac:Delivery/cbc:ActualDeliveryDate"),
        # a credit note has it in the payment means
        due_date=_date(root, "cbc:DueDate") or next((d for m in means if (d := _date(m, "cbc:PaymentDueDate"))), ""),
        currency=currency, note="\n".join(t for n in root.findall("cbc:Note", NS) if (t := (n.text or "").strip())),
        order_reference=_text(root, "cac:OrderReference/cbc:ID"), buyer_reference=_text(root, "cbc:BuyerReference"),
        corrects=[t for r in root.findall("cac:BillingReference", NS)
                  if (t := _text(r, "cac:InvoiceDocumentReference/cbc:ID"))],
        supplier=_party(root.find("cac:AccountingSupplierParty/cac:Party", NS)),
        buyer=_party(root.find("cac:AccountingCustomerParty/cac:Party", NS)),
        accounts=[Account(iban, _text(m, "cac:PayeeFinancialAccount/cac:FinancialInstitutionBranch/cbc:ID"),
                          _text(m, "cac:PayeeFinancialAccount/cbc:Name"), _text(m, "cbc:PaymentID"))
                  for m in means if (iban := _text(m, "cac:PayeeFinancialAccount/cbc:ID"))],
        items=[_item(n) for n in root.findall("cac:CreditNoteLine" if credit else "cac:InvoiceLine", NS)],
        adjustments=[a for n in root.findall("cac:AllowanceCharge", NS) if (a := _adjustment(n))],
        vat_groups=[VatGroup(_number(g, "cac:TaxCategory/cbc:Percent"), _number(g, "cbc:TaxableAmount"),
                             _number(g, "cbc:TaxAmount"), _text(g, "cac:TaxCategory/cbc:TaxExemptionReason"))
                    for g in (tax.findall("cac:TaxSubtotal", NS) if tax is not None else [])],
        net=_number(totals, "cbc:TaxExclusiveAmount"), vat=_number(tax, "cbc:TaxAmount"),
        gross=payable if gross is None else gross, prepaid=_number(totals, "cbc:PrepaidAmount"),
        rounding=_number(totals, "cbc:PayableRoundingAmount"), payable=payable, files=references)
