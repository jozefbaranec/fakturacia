"""Pango for WeasyPrint on Windows, without MSYS2.

    uv run python -m app.pango   # download it, unless WeasyPrint already works

The libraries come from the official Windows build of WeasyPrint. Its .exe and its own Python are
left out. macOS and Linux take Pango from the package manager of the system.
"""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from . import tls

ROOT = Path(__file__).resolve().parent.parent

# Change both together, the hash is shown on the release page. A new version gets a new folder,
# so that a failed update can return to the previous one.
VERSION = "70.0"
SHA256 = "ab1151f210b4e6bb7aa7a79e91a67e8ddb760094c107bfda55241b6aaefe7d53"
URL = f"https://github.com/Kozea/WeasyPrint/releases/download/v{VERSION}/weasyprint-windows-onedir.zip"

FOLDER = ROOT / ".pango" / VERSION
_SOURCE = "onedir/weasyprint/_internal/"
_PYTHON_LIBRARIES = ("libcrypto-", "libssl-")  # belong to the Python in the archive


def activate() -> None:
    """Must run before the first import of weasyprint."""
    if sys.platform == "win32" and FOLDER.is_dir():
        # Only this folder: Windows does not define the order, so two sets of libraries could mix.
        os.environ["WEASYPRINT_DLL_DIRECTORIES"] = str(FOLDER / "bin")


def _target(name: str) -> str | None:
    """Place of an archive member in FOLDER. Fontconfig looks for ../etc/fonts next to bin."""
    if not name.startswith(_SOURCE) or name.endswith("/"):
        return None
    name = name.removeprefix(_SOURCE)
    if name.startswith("etc/fonts/"):
        return name
    wanted = name == "zlib1.dll" or (name.startswith("lib") and name.endswith(".dll"))
    if "/" in name or not wanted or name.startswith(_PYTHON_LIBRARIES):
        return None
    return f"bin/{name}"


def _download() -> bytes:
    request = urllib.request.Request(URL, headers={"User-Agent": "fakturacia"})
    with urllib.request.urlopen(request, timeout=120, context=tls.context()) as response:
        return response.read()


def install() -> None:
    """Download, verify and unpack the libraries into FOLDER."""
    data = _download()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("stiahnutý súbor má iný kontrolný súčet, než má mať")
    FOLDER.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".new-", dir=FOLDER.parent) as tmp:
        staging = Path(tmp) / VERSION
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                if target := _target(name):
                    path = staging / target
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(archive.read(name))
        staging.rename(FOLDER)  # an interrupted installation leaves no half-filled folder


def _problem() -> str:
    """Why WeasyPrint does not start, otherwise an empty string. A new process, as libraries stay loaded."""
    result = subprocess.run(
        [sys.executable, "-c", "from app import pango; pango.activate(); import weasyprint"],
        cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
    output = (result.stdout + result.stderr).strip()
    return (output or str(result.returncode)) if result.returncode else ""


def main() -> int:
    problem = _problem()
    if problem and sys.platform == "win32" and not FOLDER.exists():
        print("Sťahujem Pango:", URL, flush=True)
        try:
            install()
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            print(f"Pango sa nepodarilo stiahnuť: {exc}")
            return 1
        problem = _problem()
    if problem:
        print(problem)
        print("Pango sa nepodarilo načítať.")
        return 1
    print("OK, Pango funguje")
    return 0


if __name__ == "__main__":
    sys.exit(main())
