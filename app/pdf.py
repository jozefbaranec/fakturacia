"""Invoice PDF: HTML template rendered by WeasyPrint (tagged, PDF/A-3a + PDF/UA-1) with the UBL XML
embedded as an attachment and a QR code with the payment."""

from __future__ import annotations

import io
import re
import unicodedata
from datetime import date
from urllib.parse import quote

import segno

from . import languages, logo, pango, paybysquare, payment_qr, ubl
from .invoices import InvoiceView
from .received import ReceivedDocument
from .travel import Month, Statement
from .ubl_reader import Document
from .web import templates

pango.activate()
from weasyprint import HTML, Attachment  # noqa: E402


# WeasyPrint writes the XMP of one variant only. The PDF/UA-1 identification is added to that of
# PDF/A-3a, together with the description of its schema, which PDF/A requires (ISO 19005-3, 6.6.2.3).
_PDFUA_XMP = b"""<rdf:Description xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" rdf:about=""
    xmlns:pdfuaid="http://www.aiim.org/pdfua/ns/id/"
    xmlns:pdfaExtension="http://www.aiim.org/pdfa/ns/extension/"
    xmlns:pdfaSchema="http://www.aiim.org/pdfa/ns/schema#"
    xmlns:pdfaProperty="http://www.aiim.org/pdfa/ns/property#">
  <pdfuaid:part>1</pdfuaid:part>
  <pdfaExtension:schemas><rdf:Bag><rdf:li rdf:parseType="Resource">
    <pdfaSchema:schema>PDF/UA identification schema</pdfaSchema:schema>
    <pdfaSchema:namespaceURI>http://www.aiim.org/pdfua/ns/id/</pdfaSchema:namespaceURI>
    <pdfaSchema:prefix>pdfuaid</pdfaSchema:prefix>
    <pdfaSchema:property><rdf:Seq><rdf:li rdf:parseType="Resource">
      <pdfaProperty:name>part</pdfaProperty:name>
      <pdfaProperty:valueType>Integer</pdfaProperty:valueType>
      <pdfaProperty:category>internal</pdfaProperty:category>
      <pdfaProperty:description>Part of ISO 14289 the file conforms to</pdfaProperty:description>
    </rdf:li></rdf:Seq></pdfaSchema:property>
  </rdf:li></rdf:Bag></pdfaExtension:schemas>
</rdf:Description>"""


def _declare_pdfua(_document, pdf) -> None:
    """WeasyPrint finisher: declare PDF/UA-1 in the XMP metadata."""
    metadata = pdf.objects[int(pdf.catalog["Metadata"].split()[0])]
    xmp, end, rest = b"".join(metadata.stream).rpartition(b"</rdf:RDF>")
    if not end:
        raise RuntimeError("Metadáta PDF nemajú očakávaný tvar")
    metadata.stream = [xmp + _PDFUA_XMP + end + rest]


QR_TITLE = "QR kód PAY by square s platobnými údajmi"
EPC_TITLE = "Európsky QR kód (EPC) s platobnými údajmi"


def qr_svg(inv: InvoiceView) -> str | None:
    iban = inv.supplier.get("iban")
    if not iban or inv.payable <= 0 or inv.qr_code == payment_qr.NONE:
        return None
    language = languages.LANGUAGES[inv.pdf_language]
    if inv.qr_code == payment_qr.EPC:
        text = payment_qr.epc_payload(
            name=inv.supplier.get("company_name", ""), iban=iban, bic=inv.supplier.get("bic", ""),
            amount=inv.payable, variable_symbol=inv.variable_symbol, number=inv.number)
        return text and _svg(text, language.text(EPC_TITLE), boost_error=False)
    return _pay_by_square(
        amount=inv.payable,
        iban=iban,
        bic=inv.supplier.get("bic", ""),
        currency=inv.currency,
        due_date=inv.due,
        variable_symbol=inv.variable_symbol,
        constant_symbol=inv.constant_symbol,
        note=f"Faktúra {inv.number}",
        title=language.text(QR_TITLE),
    )


def received_qr_svg(doc: ReceivedDocument) -> str | None:
    """To pay the rest of a received invoice; None when there is nothing to pay or no valid account."""
    account = doc.account
    if not account or doc.balance <= 0:
        return None
    # a reference that is no variable symbol would get lost
    reference = "" if doc.variable_symbol or account.reference == doc.number else account.reference
    return _pay_by_square(
        scalable=True, amount=doc.balance, iban=account.iban, bic=account.bic, currency=doc.currency,
        # banks refuse a payment in the past
        due_date=date.fromisoformat(doc.due_date) if doc.due_date > date.today().isoformat() else None,
        variable_symbol=doc.variable_symbol, note=" ".join(filter(None, (f"Faktúra {doc.number}", reference))))


def _pay_by_square(*, scalable: bool = False, title: str = QR_TITLE, **payment) -> str:
    return _svg(paybysquare.encode(paybysquare.payload(**payment)), title, scalable=scalable)


def _svg(text: str, title: str, *, scalable: bool = False, boost_error: bool = True) -> str:
    """scalable: the size comes from the CSS of the page; a browser would crop a fixed one."""
    buf = io.BytesIO()
    segno.make(text, error="m", micro=False, encoding="utf-8", boost_error=boost_error).save(
        buf, kind="svg", scale=4, border=0, xmldecl=False, svgns=True, dark="#000", omitsize=scalable, title=title)
    return buf.getvalue().decode()


def filename_number(inv) -> str:
    """The invoice number is free text: replace what file systems and headers cannot hold."""
    return re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]+', "-", inv.number)


def _filename(inv: InvoiceView, extension: str) -> str:
    return f"faktura-{filename_number(inv)}.{extension}"


def _ascii(filename: str) -> str:
    return unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode()


def content_disposition(kind: str, filename: str) -> str:
    """HTTP header with the UTF-8 name and an ASCII one for clients that do not know filename*."""
    return f"{kind}; filename=\"{_ascii(filename)}\"; filename*=UTF-8''{quote(filename, safe='')}"


def xml_filename(inv: InvoiceView) -> str:
    return _filename(inv, "xml")


def pdf_filename(inv: InvoiceView) -> str:
    return _filename(inv, "pdf")


def render_html(inv: InvoiceView) -> str:
    # the current logo of the company, also for older invoices (not part of the supplier snapshot)
    language = languages.LANGUAGES[inv.pdf_language]
    return templates.get_template("invoice_pdf.html").render(
        inv=inv, qr=qr_svg(inv), logo=logo.data_uri(), lang=language, _=language.text)


def build(inv: InvoiceView) -> bytes:
    xml = ubl.build(inv)
    att = Attachment(
        string=xml,
        name=_ascii(xml_filename(inv)),  # PDF readers disagree on the encoding of other names
        description=languages.LANGUAGES[inv.pdf_language].text(
            "Faktúra vo formáte UBL 2.1 (EN 16931 / Peppol BIS Billing 3.0)"),
        relationship="Alternative",
    )
    return HTML(string=render_html(inv)).write_pdf(
        attachments=[att], pdf_variant="pdf/a-3a", pdf_identifier=inv.number.encode(),
        finisher=_declare_pdfua,
    )


def received_filename(document, extension: str) -> str:
    """document: received.ReceivedDocument"""
    return f"prijata-{filename_number(document)[:80] or document.id}.{extension}"


def _no_fetch(url: str, *args, **kwargs):
    raise ValueError("Doklad od dodávateľa nesmie načítať nič zvonka")


def build_received(document: Document) -> bytes:
    """Readable form of a received XML. It is not the original."""
    html = templates.get_template("received_pdf.html").render(x=document)
    return HTML(string=html, url_fetcher=_no_fetch).write_pdf(pdf_variant="pdf/ua-1")


def travel_filename(statement: Statement) -> str:
    name = re.sub(r"[^\w]+", "-", statement.person["name"]).strip("-")
    return f"cesty-{statement.month}-{name}.pdf"


def build_travel(statement: Statement, supplier: dict[str, str]) -> bytes:
    html = templates.get_template("travel_pdf.html").render(s=statement, company=supplier)
    return HTML(string=html, url_fetcher=_no_fetch).write_pdf(pdf_variant="pdf/ua-1")


def travel_summary_filename(month: str, extension: str = "pdf") -> str:
    return f"cesty-{'suhrn' if extension == 'pdf' else 'priloha'}-{month}.{extension}"


def build_travel_summary(month: Month, supplier: dict[str, str]) -> bytes:
    html = templates.get_template("travel_summary_pdf.html").render(m=month, company=supplier,
                                                                    attachment=travel_summary_filename(month.month, "xlsx"))
    return HTML(string=html, url_fetcher=_no_fetch).write_pdf(pdf_variant="pdf/ua-1")
