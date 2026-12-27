"""Local validation of the generated UBL invoice, in three layers:

1. UBL 2.1 XML Schema (structure, data types)
2. EN 16931 business rules (CEN Schematron, compiled XSLT)
3. Peppol BIS Billing 3.0 rules incl. Slovak national rules (Schematron, compiled XSLT)

Everything runs offline from the files in app/rules/ (see scripts/update_rules.py;
the Peppol rules are downloaded during installation and skipped when missing,
the EN 16931 rules are required);
the invoice is never sent anywhere. The Schematron XSLTs are XSLT 2.0, so they run
on Saxon (saxonche) rather than lxml.
"""

from __future__ import annotations

import re
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from lxml import etree

RULES = Path(__file__).resolve().parent / "rules"
XSD = RULES / "ubl-2.1" / "maindoc" / "UBL-Invoice-2.1.xsd"
SCHEMATRONS = [
    ("EN 16931", RULES / "en16931" / "EN16931-UBL-validation.xslt"),
    ("Peppol", RULES / "peppol" / "PEPPOL-EN16931-UBL.xslt"),
]
SKIPPED = "Kontrola vynechaná"
SVRL = "{http://purl.oclc.org/dsdl/svrl}"

# Saxon objects must be used and released on their owning thread. The executor
# joins its worker at interpreter shutdown, releasing the thread-local cache there.
_validator = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fakturacia-xml")
_worker_state = threading.local()


class MissingRulesError(RuntimeError):
    pass


@dataclass
class Issue:
    layer: str      # "XSD", "EN 16931", "Peppol"
    rule: str       # e.g. "BR-CO-10", "PEPPOL-EN16931-R001"
    severity: str   # "error" | "warning"
    message: str
    location: str = ""


@dataclass
class Result:
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def complete(self) -> bool:
        """False when the Peppol rules are not installed."""
        return not any(i.rule == SKIPPED for i in self.issues)

    @property
    def ok(self) -> bool:
        return not self.errors


@cache
def _schema() -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(XSD)))


def _saxon():
    if not hasattr(_worker_state, "saxon"):
        if not dict(SCHEMATRONS)["EN 16931"].is_file():
            raise MissingRulesError("Kontrola neúplná, chýbajú pravidlá EN 16931. Spusti „uv run python "
                                    "scripts/update_rules.py“ a reštartuj aplikáciu.")
        from saxonche import PySaxonProcessor

        proc = PySaxonProcessor(license=False)
        xslt = proc.new_xslt30_processor()
        exes = [(layer, xslt.compile_stylesheet(stylesheet_file=str(path)))
                for layer, path in SCHEMATRONS if path.is_file()]
        _worker_state.saxon = proc, exes
    return _worker_state.saxon


def _xsd_issues(doc: etree._Element) -> list[Issue]:
    schema = _schema()
    if schema.validate(doc):
        return []
    return [Issue("XSD", "XSD", "error", e.message, f"riadok {e.line}") for e in schema.error_log]


def _short_location(loc: str) -> str:
    """'/*:Invoice[namespace-uri()=...][1]/*:TaxTotal[...][1]' → '/Invoice/TaxTotal'."""
    loc = re.sub(r"\[namespace-uri\(\)='[^']*'\]", "", loc)
    loc = re.sub(r"Q\{[^}]*\}|\*:", "", loc)
    return re.sub(r"\[1\]", "", loc)


def _svrl_issues(layer: str, svrl: str) -> list[Issue]:
    out = []
    root = etree.fromstring(svrl.encode())
    for el in root.iter(f"{SVRL}failed-assert", f"{SVRL}successful-report"):
        t = el.find(f"{SVRL}text")
        text = " ".join("".join(t.itertext()).split()) if t is not None else ""
        rule = el.get("id") or ""
        # messages usually start with "[RULE-ID]-"; drop the duplicate
        text = re.sub(rf"^\[{re.escape(rule)}\]\s*-?\s*", "", text) if rule else text
        sev = "warning" if el.get("flag") in ("warning", "information") else "error"
        out.append(Issue(layer, rule, sev, text, _short_location(el.get("location", ""))))
    return out


def validate(xml: bytes) -> Result:
    return _validator.submit(_validate_on_worker, xml).result()


def _validate_on_worker(xml: bytes) -> Result:
    try:
        return _validate(xml)
    except Exception as exc:
        # A Future carries exceptions back to the caller. Release any XDM nodes
        # or processors referenced by the failed frames while still on the worker.
        traceback.clear_frames(exc.__traceback__)
        raise


def _validate(xml: bytes) -> Result:
    try:
        doc = etree.fromstring(xml)
    except etree.XMLSyntaxError as e:
        return Result([Issue("XSD", "XML", "error", str(e))])

    issues = _xsd_issues(doc)
    text = xml.decode("utf-8")
    proc, exes = _saxon()
    node = proc.parse_xml(xml_text=text)
    for layer, exe in exes:
        issues += _svrl_issues(layer, exe.transform_to_string(xdm_node=node))
    if "Peppol" not in (layer for layer, _ in exes):
        issues.append(Issue("Peppol", SKIPPED, "warning",
                            "Pravidlá Peppol nie sú nainštalované. Spusti „uv run python scripts/update_rules.py "
                            "--peppol“ a reštartuj aplikáciu."))
    return Result(issues)
