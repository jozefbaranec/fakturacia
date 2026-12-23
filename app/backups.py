"""Daily and on-demand e-mail backups of the company databases."""

from __future__ import annotations

import io
import logging
import sqlite3
from contextlib import closing
from datetime import date
from hashlib import sha256
from pathlib import Path
from threading import Event
from zipfile import ZIP_DEFLATED, ZipFile

from . import db, invoices, mailer, pdf, profiles, ubl

log = logging.getLogger(__name__)


def _digest(snapshot: Path) -> str:
    # Hash the database contents rather than journal headers or unused pages.
    with closing(db.connect(snapshot)) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        digest = sha256(f"{version}\n".encode())
        for line in conn.iterdump():
            digest.update(line.encode("utf-8") + b"\n")
    return digest.hexdigest()


def _instructions(slug: str, company: str, day: str, archived: bool) -> str:
    archived_step = " Po importe ju môžeš znova archivovať." if archived else ""
    return (
        f"Záloha firmy {company} ({slug}) zo dňa {day}.\n\n"
        "1. Rozbaľ ZIP a v aplikácii Fakturácia otvor Firmy → Import.\n"
        f"2. Vyber {slug}.sqlite. Obsahuje údaje firmy, nastavenia, partnerov, faktúry a úhrady. "
        f"Použi skratku {slug}. Ak už existuje, zadaj voľnú skratku.{archived_step}\n"
        f"3. Pre SMTP nastav v súbore .env heslo ako {mailer.password_env(slug)} "
        "alebo FAKTURACIA_SMTP_PASSWORD. Pri inej skratke uprav názov premennej podľa nej. "
        "Pre Gmail pripoj účet v nastaveniach firmy heslom aplikácie. Pri pripojení cez Google OAuth "
        "najprv doplň FAKTURACIA_GOOGLE_CLIENT_ID a FAKTURACIA_GOOGLE_CLIENT_SECRET do .env.\n"
        "4. Ak bola firma pripojená na banku, pripoj ju znova v jej nastaveniach.\n\n"
        "V priečinku faktury/ sú PDF a UBL XML vygenerované z dát v zálohe. "
        "Môžeš ich otvoriť aj samostatne. Prihlasovacie údaje treba doplniť samostatne.\n"
    )


def _send_if_changed(path: Path, day: str, previous: str | None, *, force: bool = False) -> str | None:
    """Digest of the last sent backup. force: send even unchanged data and raise when e-mail is not set up."""
    with profiles.snapshot(path) as snapshot:
        token = db.use(snapshot, temporary=True)
        try:
            settings = db.get_settings()
            if error := mailer.setup_error(settings, path.stem):
                if force:
                    raise ValueError(f"Zálohu nemožno odoslať, e-mail nie je nastavený. {error}")
                return previous
            digest = _digest(snapshot)
            if digest == previous and not force:
                return previous

            company = " ".join(settings["company_name"].split()) or path.stem
            body = _instructions(path.stem, company, day, path.parent == profiles.archive_dir())
            out = io.BytesIO()
            with ZipFile(out, "w", compression=ZIP_DEFLATED) as archive:
                archive.write(snapshot, snapshot.name)
                archive.writestr("OBNOVA.txt", body)
                for inv in invoices.list_all():
                    base = f"faktury/{inv.id}-{profiles.slugify(inv.number)}/faktura"
                    archive.writestr(f"{base}.pdf", pdf.build(inv))
                    archive.writestr(f"{base}.xml", ubl.build(inv))
            mailer.send(
                settings=settings, slug=path.stem, to_self=True,
                subject=f"Fakturácia – záloha {company} ({path.stem}) – {day}", body=body,
                attachments=[(f"zaloha-{path.stem}-{day}.zip", out.getvalue(), "application", "zip")],
            )
            log.info("Záloha firmy %s bola odoslaná", path.stem)
            return digest
        finally:
            db.release(token)


def _open_state() -> sqlite3.Connection:
    state = sqlite3.connect(db.DATA_DIR / "backups.sqlite", timeout=1)
    state.execute("""
        CREATE TABLE IF NOT EXISTS backups (
            slug TEXT PRIMARY KEY, checked_on TEXT NOT NULL, digest TEXT
        )
    """)
    return state


def _record(state: sqlite3.Connection, slug: str, day: str, digest: str | None) -> None:
    state.execute(
        "INSERT INTO backups (slug, checked_on, digest) VALUES (?, ?, ?) "
        "ON CONFLICT(slug) DO UPDATE SET checked_on = excluded.checked_on, digest = excluded.digest",
        (slug, day, digest),
    )


def send_now(path: Path, today: date) -> None:
    """Send a backup of one company immediately; raises when it cannot be sent."""
    day = today.isoformat()
    digest = _send_if_changed(path, day, None, force=True)
    try:
        with closing(_open_state()) as state, state:
            _record(state, path.stem, day, digest)
    except sqlite3.Error:
        # The e-mail is already out; at worst the daily check sends the same data again.
        log.exception("Odoslanú zálohu firmy %s sa nepodarilo zaznamenať", path.stem)


def check_due(today: date, stop: Event | None = None) -> None:
    paths = profiles.profile_paths() + profiles.profile_paths(archived=True)
    if not paths:
        return
    day = today.isoformat()
    with closing(_open_state()) as state:
        checked = {r[0] for r in state.execute("SELECT slug FROM backups WHERE checked_on >= ?", (day,))}
        for path in paths:
            if stop is not None and stop.is_set():
                return
            if path.stem in checked:
                continue
            with state:
                # The separate database serializes workers without locking company data during delivery.
                state.execute("BEGIN IMMEDIATE")
                row = state.execute("SELECT checked_on, digest FROM backups WHERE slug = ?", (path.stem,)).fetchone()
                if row and row[0] >= day:
                    continue
                digest = row[1] if row else None
                try:
                    digest = _send_if_changed(path, day, digest)
                except Exception:
                    log.exception("Zálohovanie firmy %s zlyhalo", path.stem)
                _record(state, path.stem, day, digest)


def run_daily(stop: Event) -> None:
    while not stop.is_set():
        try:
            check_due(date.today(), stop)
        except Exception:
            log.exception("Kontrola záloh zlyhala")
        stop.wait(60)
