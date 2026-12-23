"""Download the official validation artefacts into app/rules/ and compile Peppol Schematron.

    uv run python scripts/update_rules.py --peppol   # installation: only the Peppol rules
    uv run python scripts/update_rules.py            # maintenance: everything

The Peppol rules are not part of the repository: OpenPeppol publishes them without
a licence that would allow redistribution. Change the versions below and re-run
without arguments to update. New rules are checked in a temporary folder first, so a failed
update leaves the current ones in place. Sources:
- UBL 2.1 XSD                  – OASIS
- EN 16931 UBL Schematron/XSLT – CEN/TC 434 (ConnectingEurope/eInvoicing-EN16931)
- Peppol BIS Billing 3 rules   – OpenPEPPOL (peppol-bis-invoice-3); compiled to XSLT with SchXslt2
"""

from __future__ import annotations

import argparse
import io
import shutil
import ssl
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import certifi
from lxml import etree
from saxonche import PySaxonProcessor

EN16931_VERSION = "1.3.17"
PEPPOL_VERSION = "3.1.0"
SCHXSLT2_VERSION = "1.11.4"

UBL_ZIP = "https://docs.oasis-open.org/ubl/os-UBL-2.1/UBL-2.1.zip"
EN16931_ZIP = (f"https://github.com/ConnectingEurope/eInvoicing-EN16931/releases/download/"
               f"validation-{EN16931_VERSION}/en16931-ubl-{EN16931_VERSION}.zip")
PEPPOL_SCH = (f"https://raw.githubusercontent.com/OpenPEPPOL/peppol-bis-invoice-3/"
              f"{PEPPOL_VERSION}/rules/sch/PEPPOL-EN16931-UBL.sch")
EN16931_LICENSE = (f"https://raw.githubusercontent.com/ConnectingEurope/eInvoicing-EN16931/"
                   f"validation-{EN16931_VERSION}/LICENSE.txt")
SCHXSLT2_ZIP = (f"https://codeberg.org/SchXslt/schxslt2/releases/download/"
                f"v{SCHXSLT2_VERSION}/schxslt2-{SCHXSLT2_VERSION}.zip")

RULES = Path(__file__).resolve().parent.parent / "app" / "rules"
OPEN_RULES = ("ubl-2.1", "en16931")


def fetch(url: str) -> bytes:
    print("↓", url)
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(certifi.where())  # see app/tls.py; a fresh Windows lacks some roots
    with urllib.request.urlopen(url, timeout=120, context=ctx) as r:
        return r.read()


def extract(zf: zipfile.ZipFile, prefix: str, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for name in zf.namelist():
        if name.startswith(prefix) and not name.endswith("/"):
            (dest / Path(name).name).write_bytes(zf.read(name))


def stage_open_rules(staging: Path) -> None:
    with zipfile.ZipFile(io.BytesIO(fetch(UBL_ZIP))) as zf:
        extract(zf, "xsd/maindoc/UBL-Invoice-2.1.xsd", staging / "ubl-2.1" / "maindoc")
        extract(zf, "xsd/common/", staging / "ubl-2.1" / "common")
    etree.XMLSchema(etree.parse(str(staging / "ubl-2.1" / "maindoc" / "UBL-Invoice-2.1.xsd")))

    with zipfile.ZipFile(io.BytesIO(fetch(EN16931_ZIP))) as zf:
        extract(zf, "xslt/EN16931-UBL-validation.xslt", staging / "en16931")
    (staging / "en16931" / "LICENSE.txt").write_bytes(fetch(EN16931_LICENSE))
    with PySaxonProcessor(license=False) as proc:
        check_stylesheet(proc, staging / "en16931" / "EN16931-UBL-validation.xslt")


def stage_peppol(staging: Path) -> None:
    peppol = staging / "peppol"
    peppol.mkdir()
    (peppol / "PEPPOL-EN16931-UBL.sch").write_bytes(fetch(PEPPOL_SCH))

    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(io.BytesIO(fetch(SCHXSLT2_ZIP))) as zf:
            zf.extractall(tmp)
        transpiler = next(Path(tmp).rglob("transpile.xsl"))
        with PySaxonProcessor(license=False) as proc:
            xslt = proc.new_xslt30_processor()
            exe = xslt.compile_stylesheet(stylesheet_file=str(transpiler))
            exe.transform_to_file(source_file=str(peppol / "PEPPOL-EN16931-UBL.sch"),
                                  output_file=str(peppol / "PEPPOL-EN16931-UBL.xslt"))
            check_stylesheet(proc, peppol / "PEPPOL-EN16931-UBL.xslt")


def check_stylesheet(proc: PySaxonProcessor, path: Path) -> None:
    """Raise unless the rules compile and produce a report for an (empty) invoice."""
    exe = proc.new_xslt30_processor().compile_stylesheet(stylesheet_file=str(path))
    node = proc.parse_xml(xml_text='<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"/>')
    if "failed-assert" not in (exe.transform_to_string(xdm_node=node) or ""):
        raise RuntimeError(f"Pravidlá {path.name} nefungujú, pôvodné ostali bez zmeny.")


def replace_rules(staging: Path, names: tuple[str, ...]) -> None:
    """Swap the staged folders in; if any swap fails, put all the previous ones back."""
    backup = staging / "previous"
    backup.mkdir()
    try:
        for name in names:
            if (RULES / name).exists():
                (RULES / name).rename(backup / name)
            (staging / name).rename(RULES / name)
    except OSError:
        for previous in list(backup.iterdir()):
            shutil.rmtree(RULES / previous.name, ignore_errors=True)
            previous.rename(RULES / previous.name)
        raise


def update(only_peppol: bool) -> None:
    # Next to the rules, so that the final rename stays on the same disk.
    with tempfile.TemporaryDirectory(prefix=".rules-", dir=RULES.parent) as tmp:
        staging = Path(tmp)
        if not only_peppol:
            stage_open_rules(staging)
        stage_peppol(staging)
        replace_rules(staging, ("peppol",) if only_peppol else (*OPEN_RULES, "peppol"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Stiahne pravidlá na kontrolu XML do app/rules/.")
    parser.add_argument("--peppol", action="store_true", help="iba pravidlá Peppol (pri inštalácii)")
    only_peppol = parser.parse_args().peppol
    update(only_peppol)
    if only_peppol:
        print("OK →", RULES / "peppol")
        return
    (RULES / "VERSIONS.txt").write_text(
        "UBL 2.1 XSD (OASIS)\n"
        f"EN 16931 UBL validation artefacts {EN16931_VERSION}\n"
        f"Peppol BIS Billing 3 rules {PEPPOL_VERSION} (compiled with SchXslt2 {SCHXSLT2_VERSION}, not in the repository)\n",
        encoding="utf-8",
    )
    print("OK →", RULES)


if __name__ == "__main__":
    main()
