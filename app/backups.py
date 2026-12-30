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
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile

from . import db, invoices, mailer, pdf, profiles, travel, ubl, updates, version
from .web import templates

log = logging.getLogger(__name__)

# Gmail refuses messages above 25 MB, which is 18 MB before the encoding. The rest is left for invoices.
MAX_TRAVEL_FILES = 12_000_000


def _digest(snapshot: Path) -> str:
    # Hash the database contents rather than journal headers or unused pages.
    with closing(db.connect(snapshot)) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        digest = sha256(f"{version}\n".encode())
        for line in conn.iterdump():
            digest.update(line.encode("utf-8") + b"\n")
    return digest.hexdigest()


def _message(slug: str, company: str, day: str, archived: bool, invs: list[invoices.InvoiceView],
             missing_files: int = 0) -> tuple[str, str]:
    """Plain text (also OBNOVA.txt in the archive) and HTML of the backup e-mail."""
    facts = [("Skratka firmy", slug), ("Počet faktúr", str(len(invs)))]
    if invs:
        facts += [
            ("Naposledy vystavená", invs[0].number),  # list_all() starts with the newest
            ("Neuhradené", str(sum(not inv.is_paid for inv in invs))),
            ("Po splatnosti", str(sum(inv.is_overdue for inv in invs))),
        ]
    if missing_files:
        facts.append(("Doklady k cestám bez súboru", f"{missing_files}, najstaršie sa do e-mailu nezmestili. "
                      "Úplnú zálohu urobíš cez Firmy → Exportovať."))
    current = version.CURRENT.version
    facts.append(("Verzia aplikácie", version.CURRENT.label))
    contents = [
        (f"{slug}.sqlite", "údaje firmy, nastavenia, partneri, faktúry a úhrady, aj prijaté faktúry s pôvodným XML "
                            "a prílohami, pracovné cesty a doklady k nim. Z tohto súboru sa firma obnovuje."),
        ("faktury/", "vystavené faktúry, PDF a UBL XML vygenerované z dát v zálohe, pomenované podľa čísla faktúry. "
                     "Môžeš ich otvoriť aj bez aplikácie."),
        ("OBNOVA.txt", "tento návod."),
    ]
    download = (f"Na obnovu potrebuješ aplikáciu Fakturácia vo verzii {current} alebo novšej. "
                "Je zadarmo pre macOS, Windows a Linux.")
    links = [
        ("Stiahnuť a nainštalovať", f"{updates.PROJECT_URL}#{quote('inštalácia')}"),
        ("Najnovšie vydanie", updates.LATEST_URL),
        ("Návod na obnovu", f"{updates.PROJECT_URL}#obnova"),
        ("Nahlásiť problém", f"{updates.PROJECT_URL}/issues"),
    ]
    steps = [
        "Nainštaluj aplikáciu, ak ju v počítači nemáš.",
        "Rozbaľ ZIP z prílohy a v aplikácii otvor Firmy → Import.",
        f"Vyber {slug}.sqlite a použi skratku {slug}. Ak už existuje, zadaj voľnú skratku."
        + (" Po importe môžeš firmu znova archivovať." if archived else ""),
        "Nastav znova odosielanie e-mailov, heslá v zálohe nie sú. Pri Gmaile pripoj účet v nastaveniach firmy "
        f"heslom aplikácie. Pri SMTP nastav v súbore .env heslo ako {mailer.password_env(slug)} "
        "alebo FAKTURACIA_SMTP_PASSWORD. Pri inej skratke uprav názov premennej podľa nej. "
        "Pri pripojení cez Google OAuth najprv doplň FAKTURACIA_GOOGLE_CLIENT_ID "
        "a FAKTURACIA_GOOGLE_CLIENT_SECRET do .env.",
        "Ak bola firma pripojená na banku alebo digitálneho poštára, pripoj ich znova v jej nastaveniach. Novšie prijaté "
        "faktúry, než je záloha, potom načítaš cez Prijaté → Načítať aj prevzaté. Znova pripoj aj AI na čítanie bločkov.",
    ]
    warning = ("Príloha nie je šifrovaná a obsahuje faktúry aj údaje partnerov. "
               "Nepreposielaj ju a chráň prístup k tejto schránke.")
    footer = ("Zálohu poslala aplikácia Fakturácia z tvojho počítača. Automaticky ju posiela najviac raz denne "
              "a iba vtedy, keď sa údaje firmy zmenili. Hneď ju odošleš cez Nastavenia → Zálohovať teraz.")

    text = "\n\n".join([
        f"Záloha firmy {company} ({slug}) zo dňa {day}.",
        "\n".join(f"{name}: {value}" for name, value in facts),
        "ČO JE V PRÍLOHE\n" + "\n".join(f"- {name}: {what}" for name, what in contents),
        f"STIAHNUTIE APLIKÁCIE\n{download}\n" + "\n".join(f"- {name}: {url}" for name, url in links),
        "AKO OBNOVIŤ ÚDAJE\n" + "\n".join(f"{n}. {step}" for n, step in enumerate(steps, 1)),
        warning, footer,
    ]) + "\n"
    html = templates.get_template("backup_email.html").render(
        company=company, day=day, facts=facts, contents=contents, download=download, links=links, steps=steps,
        warning=warning, footer=footer)
    return text, html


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
            invs = invoices.list_all()
            missing = travel.trim_files(MAX_TRAVEL_FILES)  # the snapshot is a temporary copy
            body, html = _message(path.stem, company, day, path.parent == profiles.archive_dir(), invs, missing)
            out = io.BytesIO()
            with ZipFile(out, "w", compression=ZIP_DEFLATED) as archive:
                archive.write(snapshot, snapshot.name)
                archive.writestr("OBNOVA.txt", body)
                used: set[str] = set()
                for inv in sorted(invs, key=lambda inv: inv.id):
                    base = f"faktury/faktura_{pdf.filename_number(inv)}"
                    # FA/01 and FA-01, or fa1 and FA1 on macOS and Windows, would overwrite each other.
                    while base.casefold() in used:
                        base += f"_{inv.id}"
                    used.add(base.casefold())
                    archive.writestr(f"{base}.pdf", pdf.build(inv))
                    archive.writestr(f"{base}.xml", ubl.build(inv))
            mailer.send(
                settings=settings, slug=path.stem, to_self=True,
                subject=f"Fakturácia – záloha {company} ({path.stem}) – {day}", body=body, html=html,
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
