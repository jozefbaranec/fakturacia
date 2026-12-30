"""Vytvorí fakturacia.zip vydania: python3 scripts/make_zip.py v2.3.0 fakturacia.zip

Spúšťa ho .github/workflows/release-zip.yml. K súborom z gitu pridá zoznam SUBORY.sha256 s kontrolnými súčtami.
Podľa neho sa kópia zo ZIP rozpozná ako vydaná (app/version.py) a dá sa aktualizovať (scripts/update.py).
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FILE_LIST = "SUBORY.sha256"


def make(tag: str, target: Path, repo: Path = REPO) -> None:
    """Pack the current commit, which must be the release."""
    shown = subprocess.run(["git", "show", "HEAD:pyproject.toml"], cwd=repo, check=True, capture_output=True).stdout
    version = tomllib.loads(shown.decode("utf-8"))["project"]["version"]
    if tag != f"v{version}":
        raise SystemExit(f"Štítok {tag} nesedí s verziou {version} v pyproject.toml.")
    prefix = f"fakturacia-{version}/"
    subprocess.run(["git", "archive", "--format=zip", f"--prefix={prefix}", f"--output={target.resolve()}", "HEAD"],
                   cwd=repo, check=True)
    with zipfile.ZipFile(target, "a", zipfile.ZIP_DEFLATED) as archive:
        lines = [f"{hashlib.sha256(archive.read(entry)).hexdigest()}  {entry.filename.removeprefix(prefix)}\n"
                 for entry in archive.infolist() if not entry.is_dir()]
        archive.writestr(prefix + FILE_LIST, "".join(lines))


if __name__ == "__main__":
    make(sys.argv[1], Path(sys.argv[2]))
