"""Billing profiles: one own company = one SQLite file in data/profiles/.

A profile is moved to another computer by copying its file. The slug (file name
without .sqlite) appears in URLs (/p/<slug>/...) and in the .env name of its
SMTP password."""

from __future__ import annotations

import re
import shutil
import sqlite3
import tempfile
import unicodedata
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import db, journal

SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
SQLITE_MAGIC = b"SQLite format 3\x00"


def profiles_dir() -> Path:
    return db.DATA_DIR / "profiles"


def archive_dir() -> Path:
    return profiles_dir() / "archiv"


def legacy_db() -> Path:
    """The single database used before billing profiles existed."""
    return db.DATA_DIR / "fakturacia.sqlite"


@dataclass
class Profile:
    slug: str
    name: str
    path: Path
    archived: bool = False

    @property
    def label(self) -> str:
        return self.name or self.slug


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:64].strip("-") or "firma"


def valid_slug(slug: str) -> bool:
    return bool(SLUG_RE.match(slug))


def path_of(slug: str, archived: bool = False) -> Path:
    if not valid_slug(slug):
        raise ValueError(f"Neplatná skratka firmy: {slug!r}")
    return (archive_dir() if archived else profiles_dir()) / f"{slug}.sqlite"


def exists(slug: str) -> bool:
    return valid_slug(slug) and path_of(slug).is_file()


def _company_name(path: Path) -> str:
    db.init(path)
    conn = db.connect(path)
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = 'company_name'").fetchone()
    finally:
        conn.close()
    return row["value"] if row else ""


def get(slug: str) -> Profile:
    path = path_of(slug)
    if not path.is_file():
        raise ValueError(f"Firma {slug} neexistuje")
    return Profile(slug, _company_name(path), path)


def profile_paths(archived: bool = False) -> list[Path]:
    folder = archive_dir() if archived else profiles_dir()
    return sorted(p for p in folder.glob("*.sqlite") if valid_slug(p.stem) and p.is_file())


def list_all(archived: bool = False) -> list[Profile]:
    out = [Profile(p.stem, _company_name(p), p, archived) for p in profile_paths(archived)]
    return sorted(out, key=lambda p: p.label.lower())


def _free_slug(base: str) -> str:
    slug, n = base, 2
    while path_of(slug).exists() or path_of(slug, archived=True).exists():
        slug = f"{base[:60]}-{n}"
        n += 1
    return slug


def create(company_name: str, slug: str = "", details: dict[str, str] | None = None) -> Profile:
    """A new company file. `details` are further company_* settings (e.g. from a register)."""
    company_name = company_name.strip()
    if not company_name:
        raise ValueError("Zadaj názov firmy")
    slug = slug.strip().lower() or _free_slug(slugify(company_name))
    if not valid_slug(slug):
        raise ValueError("Skratka smie obsahovať len malé písmená bez diakritiky, číslice a pomlčky")
    path = path_of(slug)
    if path.exists() or path_of(slug, archived=True).exists():
        raise ValueError(f"Firma so skratkou {slug} už existuje")
    path.parent.mkdir(parents=True, exist_ok=True)
    db.init(path)
    conn = db.connect(path)
    try:
        values = {k: v.strip() for k, v in (details or {}).items()
                  if k.startswith("company_") and k in db.DEFAULT_SETTINGS and v and v.strip()}
        values["company_name"] = company_name
        conn.executemany("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", values.items())
        journal.collect(conn)
        conn.commit()
    finally:
        conn.close()
    return Profile(slug, company_name, path)


@contextmanager
def snapshot(path: Path):
    """Make a standalone SQLite copy, including committed WAL data."""
    with tempfile.TemporaryDirectory() as tmp:
        dest_path = Path(tmp) / path.name
        with (
            closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(dest_path)) as dest,
        ):
            src.backup(dest)
            dest.execute("PRAGMA journal_mode = DELETE")
        yield dest_path


def export_bytes(slug: str) -> bytes:
    """A consistent copy of the profile's database (SQLite online backup)."""
    with snapshot(path_of(slug)) as dest_path:
        return dest_path.read_bytes()


def import_bytes(data: bytes, filename: str = "", slug: str = "") -> Profile:
    """Add a profile from an uploaded database file. Older files are migrated."""
    if not data.startswith(SQLITE_MAGIC):
        raise ValueError("Súbor nie je SQLite databáza")
    slug = slug.strip().lower() or _free_slug(slugify(Path(filename).stem))
    if not valid_slug(slug):
        raise ValueError("Skratka smie obsahovať len malé písmená bez diakritiky, číslice a pomlčky")
    path = path_of(slug)
    if path.exists() or path_of(slug, archived=True).exists():
        raise ValueError(f"Firma so skratkou {slug} už existuje – zvoľ inú skratku")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp) / f"{slug}.sqlite"
        tmp_path.write_bytes(data)
        conn = sqlite3.connect(tmp_path)
        try:
            ok = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        except sqlite3.DatabaseError as e:
            raise ValueError(f"Súbor je poškodený: {e}") from e
        finally:
            conn.close()
        if not ok:
            raise ValueError("Súbor je poškodený (integrity_check)")
        if not {"settings", "partners", "invoices", "invoice_items"} <= tables:
            raise ValueError("Súbor nie je databáza Fakturácie")
        db.init(tmp_path)  # migrate before it becomes visible
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(tmp_path, path)
    return get(slug)


def archive(slug: str) -> None:
    src = path_of(slug)
    if not src.is_file():
        raise ValueError(f"Firma {slug} neexistuje")
    dest = path_of(slug, archived=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise ValueError(f"V archíve už je firma {slug}")
    shutil.move(src, dest)


def restore(slug: str) -> None:
    src = path_of(slug, archived=True)
    if not src.is_file():
        raise ValueError(f"Firma {slug} nie je v archíve")
    dest = path_of(slug)
    if dest.exists():
        raise ValueError(f"Firma {slug} už existuje")
    shutil.move(src, dest)


def migrate_legacy() -> Profile | None:
    """Move the pre-profiles data/fakturacia.sqlite into data/profiles/ once."""
    old = legacy_db()
    if not old.is_file() or list_all() or list_all(archived=True):
        return None
    db.init(old)  # migrates (with a backup next to it) to the current schema
    slug = _free_slug(slugify(_company_name(old) or "moja-firma"))
    dest = path_of(slug)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(old, dest)
    return get(slug)
