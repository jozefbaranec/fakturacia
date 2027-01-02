"""SQLite storage, plain sqlite3, no ORM. Every billing profile (own company) is
one self-contained database file; the file in use is chosen per request."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime
from pathlib import Path

from . import journal
from .calc import compute, lines_from_rows

DATA_DIR = Path(os.environ.get("FAKTURACIA_DATA", Path(__file__).resolve().parent.parent / "data"))

# Database of the billing profile the current request works with.
_current: ContextVar[Path | None] = ContextVar("fakturacia_db", default=None)


def use(path: Path | None, *, temporary: bool = False) -> Token:
    """Make `path` the database of this request/context (migrating it if needed);
    None means no company is selected."""
    if path is not None:
        init(path, cache=not temporary)
    return _current.set(path)


def release(token: Token) -> None:
    _current.reset(token)


def current_path() -> Path | None:
    return _current.get()

# Schema as it was before versioned migrations (user_version 0). Kept frozen:
# never edit it, add a new migration instead.
SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS partners (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    street      TEXT NOT NULL DEFAULT '',
    city        TEXT NOT NULL DEFAULT '',
    zip         TEXT NOT NULL DEFAULT '',
    country     TEXT NOT NULL DEFAULT 'SK',
    ico         TEXT NOT NULL DEFAULT '',
    dic         TEXT NOT NULL DEFAULT '',
    ic_dph      TEXT NOT NULL DEFAULT '',
    email       TEXT NOT NULL DEFAULT '',
    email_cc    TEXT NOT NULL DEFAULT '',
    buyer_reference TEXT NOT NULL DEFAULT '',
    due_days    INTEGER,
    note        TEXT NOT NULL DEFAULT '',
    archived    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS invoices (
    id              INTEGER PRIMARY KEY,
    number          TEXT NOT NULL UNIQUE,
    partner_id      INTEGER REFERENCES partners(id),
    buyer_json      TEXT NOT NULL,          -- snapshot of the partner at issue time
    supplier_json   TEXT NOT NULL,          -- snapshot of own company at issue time
    issue_date      TEXT NOT NULL,
    delivery_date   TEXT NOT NULL,
    due_date        TEXT NOT NULL,
    variable_symbol TEXT NOT NULL DEFAULT '',
    constant_symbol TEXT NOT NULL DEFAULT '',
    buyer_reference TEXT NOT NULL DEFAULT '',
    order_reference TEXT NOT NULL DEFAULT '',
    currency        TEXT NOT NULL DEFAULT 'EUR',
    note            TEXT NOT NULL DEFAULT '',
    footer_note     TEXT NOT NULL DEFAULT '',
    paid_date       TEXT,
    sent_at         TEXT,
    sent_to         TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS invoice_items (
    id          INTEGER PRIMARY KEY,
    invoice_id  INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    description TEXT NOT NULL,
    quantity    TEXT NOT NULL,   -- decimals stored as text
    unit        TEXT NOT NULL DEFAULT 'ks',
    unit_price  TEXT NOT NULL,   -- without VAT
    vat_rate    TEXT NOT NULL
);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or _current.get()
    if path is None:
        raise RuntimeError("Nie je vybraný fakturačný profil")
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA recursive_triggers = ON")  # INSERT OR REPLACE records also the row it deletes
    return conn


# Synchronous compound writes share a connection only inside an explicit atomic block.
_active: ContextVar[tuple[Path, sqlite3.Connection] | None] = ContextVar("active_write", default=None)


@contextmanager
def atomic(*, foreign_keys: bool = True):
    """Commit only at the outer boundary. Errors must propagate to the outer caller.
    foreign_keys=False: no cascades, the caller runs PRAGMA foreign_key_check."""
    with tx() as conn:
        if _active.get() is not None:
            if not foreign_keys:
                raise RuntimeError("Kontrola väzieb sa nedá vypnúť uprostred zápisu.")
            yield conn
            return
        if not foreign_keys:
            conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN IMMEDIATE")
        token = _active.set((current_path(), conn))
        try:
            yield conn
        finally:
            _active.reset(token)


@contextmanager
def tx():
    if active := _active.get():
        if current_path() != active[0]:
            raise RuntimeError("Počas zápisu sa nedá zmeniť firma.")
        yield active[1]
        return
    conn = connect()
    try:
        yield conn
        change = journal.collect(conn)
        conn.commit()
        journal.committed(conn, change)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------- migrations ----------

def _statements(script: str) -> list[str]:
    return [st.strip() for st in script.split(";") if st.strip()]


def _m1_base_schema(c: sqlite3.Connection) -> None:
    for st in _statements(SCHEMA_V1):
        c.execute(st)


# Profile columns as of migration 2 (frozen: migrations must not follow later
# changes of DEFAULT_SETTINGS).
_V2_PROFILE_KEYS = (
    "company_name", "company_street", "company_city", "company_zip", "company_country",
    "company_ico", "company_dic", "company_ic_dph", "company_register", "company_email",
    "company_phone", "company_web", "bank_name", "iban", "bic", "issued_by", "number_format",
    "default_due_days", "default_vat_rate", "default_note", "default_footer", "email_subject",
    "email_body", "smtp_host", "smtp_port", "smtp_user", "smtp_security", "smtp_from", "smtp_bcc",
)


def _m2_profiles(c: sqlite3.Connection) -> None:
    """Own-company data moves from `settings` into billing profile #1 and every
    invoice is tied to a profile; invoice numbers are unique per profile."""
    defaults = {k: DEFAULT_SETTINGS.get(k, "") for k in _V2_PROFILE_KEYS}
    cols = ",\n".join(
        f"    {k} TEXT NOT NULL DEFAULT '{v.replace(chr(39), chr(39) * 2)}'"
        for k, v in defaults.items()
    )
    c.execute(f"""
        CREATE TABLE profiles (
            id         INTEGER PRIMARY KEY,
            label      TEXT NOT NULL DEFAULT '',
            archived   INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
        {cols}
        )""")
    old = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings")}
    values = {k: old.get(k, v) for k, v in defaults.items()}
    c.execute(
        f"INSERT INTO profiles (id, {', '.join(values)}) VALUES (1, {', '.join('?' * len(values))})",
        list(values.values()),
    )
    c.execute(f"DELETE FROM settings WHERE key IN ({', '.join('?' * len(defaults))})",
              list(defaults))
    c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('active_profile_id', '1')")

    # SQLite cannot drop a UNIQUE constraint: rebuild the table.
    c.execute("""
        CREATE TABLE invoices_new (
            id              INTEGER PRIMARY KEY,
            profile_id      INTEGER NOT NULL REFERENCES profiles(id),
            number          TEXT NOT NULL,
            partner_id      INTEGER REFERENCES partners(id),
            buyer_json      TEXT NOT NULL,          -- snapshot of the partner at issue time
            supplier_json   TEXT NOT NULL,          -- snapshot of own company at issue time
            issue_date      TEXT NOT NULL,
            delivery_date   TEXT NOT NULL,
            due_date        TEXT NOT NULL,
            variable_symbol TEXT NOT NULL DEFAULT '',
            constant_symbol TEXT NOT NULL DEFAULT '',
            buyer_reference TEXT NOT NULL DEFAULT '',
            order_reference TEXT NOT NULL DEFAULT '',
            currency        TEXT NOT NULL DEFAULT 'EUR',
            note            TEXT NOT NULL DEFAULT '',
            footer_note     TEXT NOT NULL DEFAULT '',
            paid_date       TEXT,
            sent_at         TEXT,
            sent_to         TEXT,
            created_at      TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (profile_id, number)
        )""")
    keep = [r["name"] for r in c.execute("PRAGMA table_info(invoices)")]
    c.execute(f"INSERT INTO invoices_new (profile_id, {', '.join(keep)}) "
              f"SELECT 1, {', '.join(keep)} FROM invoices")
    c.execute("DROP TABLE invoices")
    c.execute("ALTER TABLE invoices_new RENAME TO invoices")
    c.execute("CREATE INDEX invoices_profile ON invoices (profile_id)")


def _m3_one_profile_per_file(c: sqlite3.Connection) -> None:
    """Billing profiles became separate database files: undo migration 2. The
    profile row goes back to `settings`, invoices lose profile_id and numbers are
    unique in the file again."""
    p = c.execute("SELECT * FROM profiles WHERE id = 1").fetchone()
    c.execute("DELETE FROM settings WHERE key = 'active_profile_id'")
    if p:
        c.executemany("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                      [(k, p[k]) for k in _V2_PROFILE_KEYS])
    c.execute("""
        CREATE TABLE invoices_new (
            id              INTEGER PRIMARY KEY,
            number          TEXT NOT NULL UNIQUE,
            partner_id      INTEGER REFERENCES partners(id),
            buyer_json      TEXT NOT NULL,          -- snapshot of the partner at issue time
            supplier_json   TEXT NOT NULL,          -- snapshot of own company at issue time
            issue_date      TEXT NOT NULL,
            delivery_date   TEXT NOT NULL,
            due_date        TEXT NOT NULL,
            variable_symbol TEXT NOT NULL DEFAULT '',
            constant_symbol TEXT NOT NULL DEFAULT '',
            buyer_reference TEXT NOT NULL DEFAULT '',
            order_reference TEXT NOT NULL DEFAULT '',
            currency        TEXT NOT NULL DEFAULT 'EUR',
            note            TEXT NOT NULL DEFAULT '',
            footer_note     TEXT NOT NULL DEFAULT '',
            paid_date       TEXT,
            sent_at         TEXT,
            sent_to         TEXT,
            created_at      TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
        )""")
    keep = [r["name"] for r in c.execute("PRAGMA table_info(invoices)") if r["name"] != "profile_id"]
    if c.execute("SELECT count(*) FROM invoices WHERE profile_id != 1").fetchone()[0]:
        raise RuntimeError("Databáza obsahuje faktúry viacerých profilov – rozdeľ ich ručne")
    c.execute(f"INSERT INTO invoices_new ({', '.join(keep)}) SELECT {', '.join(keep)} FROM invoices")
    c.execute("DROP TABLE invoices")
    c.execute("ALTER TABLE invoices_new RENAME TO invoices")
    c.execute("DROP TABLE profiles")


def _m4_invoice_payments(c: sqlite3.Connection) -> None:
    c.execute("ALTER TABLE invoices ADD COLUMN advance_amount TEXT NOT NULL DEFAULT '0.00'")
    c.execute("""
        CREATE TABLE invoice_payments (
            id           INTEGER PRIMARY KEY,
            invoice_id   INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
            payment_date TEXT NOT NULL,
            amount       TEXT NOT NULL
        )""")
    c.execute("CREATE INDEX invoice_payments_invoice ON invoice_payments (invoice_id)")
    for inv in c.execute("SELECT id, paid_date FROM invoices WHERE paid_date != ''"):
        items = c.execute("SELECT * FROM invoice_items WHERE invoice_id = ?", (inv["id"],))
        amount = abs(compute(lines_from_rows(items)).gross)  # credit notes: refunded amount
        c.execute(
            "INSERT INTO invoice_payments (invoice_id, payment_date, amount) VALUES (?, ?, ?)",
            (inv["id"], inv["paid_date"], str(amount)),
        )
    c.execute("ALTER TABLE invoices DROP COLUMN paid_date")


def _m5_assets(c: sqlite3.Connection) -> None:
    """Binary files of the company (the logo), kept in the file so it stays portable."""
    c.execute("""
        CREATE TABLE assets (
            name       TEXT PRIMARY KEY,
            mime       TEXT NOT NULL,
            data       BLOB NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""")


def _m6_deleted_numbers(c: sqlite3.Connection) -> None:
    """Numbers of deleted invoices, so that they are not offered to another document."""
    c.execute("""
        CREATE TABLE deleted_invoice_numbers (
            number     TEXT PRIMARY KEY,
            issue_date TEXT NOT NULL
        )""")


def _m7_vat_regime(c: sqlite3.Connection) -> None:
    """VAT regime (see app/vat.py) and the statement it requires on the invoice."""
    c.execute("ALTER TABLE invoices ADD COLUMN vat_regime TEXT NOT NULL DEFAULT 'domestic'")
    c.execute("ALTER TABLE invoices ADD COLUMN vat_text TEXT NOT NULL DEFAULT ''")


def _m8_bank_transactions(c: sqlite3.Connection) -> None:
    """Incoming bank payments and their link to invoice payments."""
    c.execute("""
        CREATE TABLE bank_transactions (
            id                INTEGER PRIMARY KEY,
            connector         TEXT NOT NULL,   -- see app/banks.py
            account           TEXT NOT NULL,   -- own IBAN
            bank_id           TEXT NOT NULL,   -- identifier given by the bank
            booked_on         TEXT NOT NULL,
            amount            TEXT NOT NULL,
            currency          TEXT NOT NULL,
            counterparty_name TEXT NOT NULL DEFAULT '',
            counterparty_iban TEXT NOT NULL DEFAULT '',
            variable_symbol   TEXT NOT NULL DEFAULT '',
            message           TEXT NOT NULL DEFAULT '',
            ignored           INTEGER NOT NULL DEFAULT 0,
            created_at        TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (connector, account, bank_id)
        )""")
    c.execute("ALTER TABLE invoice_payments ADD COLUMN "
              "bank_transaction_id INTEGER REFERENCES bank_transactions(id)")
    # 1: created by the assignment and removed with it; 0: entered by hand, only linked
    c.execute("ALTER TABLE invoice_payments ADD COLUMN from_bank INTEGER NOT NULL DEFAULT 0")
    c.execute("CREATE UNIQUE INDEX invoice_payments_bank "
              "ON invoice_payments (bank_transaction_id, invoice_id)")


def _m9_peppol_documents(c: sqlite3.Connection) -> None:
    """Invoices handed over to the digital postman, with the exact XML (see app/peppol_invoices.py)."""
    c.execute("""
        CREATE TABLE peppol_documents (
            invoice_id   INTEGER PRIMARY KEY REFERENCES invoices(id) ON DELETE CASCADE,
            connector    TEXT NOT NULL,             -- see app/peppol.py
            test         INTEGER NOT NULL,          -- 1: test environment, does not lock the invoice
            sender       TEXT NOT NULL,
            receiver     TEXT NOT NULL,
            xml          BLOB NOT NULL,
            state        TEXT NOT NULL,             -- "sending" until the postman answers
            reason       TEXT NOT NULL DEFAULT '',
            detail       TEXT NOT NULL DEFAULT '',
            provider_id  TEXT NOT NULL DEFAULT '',  -- identifier given by the postman
            fs_state     TEXT NOT NULL DEFAULT '',  -- report to the tax office
            sent_at      TEXT NOT NULL DEFAULT '',
            delivered_at TEXT NOT NULL DEFAULT '',
            checked_at   TEXT NOT NULL DEFAULT ''
        )""")


def _m10_received_documents(c: sqlite3.Connection) -> None:
    """Invoices and credit notes from suppliers, with the original XML (see app/received.py)."""
    c.execute("""
        CREATE TABLE received_documents (
            id              INTEGER PRIMARY KEY,
            connector       TEXT NOT NULL,             -- see app/peppol.py
            test            INTEGER NOT NULL,          -- 1: test environment
            receiver        TEXT NOT NULL,             -- own Peppol ID
            provider_id     TEXT NOT NULL,             -- identifier given by the postman
            type_id         TEXT NOT NULL,
            sender          TEXT NOT NULL,
            received_at     TEXT NOT NULL,
            xml             BLOB NOT NULL,             -- never changed
            kind            TEXT NOT NULL,             -- "invoice", "credit", "other" (unreadable) or "missing" (wiped
                                                       -- by the postman before the download, the XML is empty)
            number          TEXT NOT NULL DEFAULT '',
            supplier_name   TEXT NOT NULL DEFAULT '',
            buyer_json      TEXT NOT NULL DEFAULT '{}', -- to compare it with the own company in the list
            issue_date      TEXT NOT NULL DEFAULT '',
            due_date        TEXT NOT NULL DEFAULT '',
            currency        TEXT NOT NULL DEFAULT 'EUR',
            total           TEXT NOT NULL DEFAULT '0', -- with VAT, negative for a credit note
            payable         TEXT NOT NULL DEFAULT '0',
            available_until TEXT NOT NULL DEFAULT '',  -- when the postman wipes its copy, empty when unknown or never
            acknowledged    INTEGER NOT NULL DEFAULT 0, -- 1: the postman knows that it is stored
            seen            INTEGER NOT NULL DEFAULT 0,
            stored_at       TEXT NOT NULL,
            UNIQUE (connector, receiver, provider_id)
        )""")
    c.execute("""
        CREATE TABLE received_payments (
            id           INTEGER PRIMARY KEY,
            document_id  INTEGER NOT NULL REFERENCES received_documents(id) ON DELETE CASCADE,
            payment_date TEXT NOT NULL,
            amount       TEXT NOT NULL
        )""")
    c.execute("CREATE INDEX received_payments_document ON received_payments (document_id)")


def _m11_pdf_language(c: sqlite3.Connection) -> None:
    """Language of the PDF (see app/languages.py), of the partner as the default for new invoices."""
    c.execute("ALTER TABLE partners ADD COLUMN pdf_language TEXT NOT NULL DEFAULT 'sk'")
    c.execute("ALTER TABLE invoices ADD COLUMN pdf_language TEXT NOT NULL DEFAULT 'sk'")


def _m12_qr_code(c: sqlite3.Connection) -> None:
    """Format of the QR code (see app/payment_qr.py). Issued invoices keep PAY by square,
    partners get the format by their country."""
    c.execute("ALTER TABLE partners ADD COLUMN qr_code TEXT NOT NULL DEFAULT ''")
    c.execute("ALTER TABLE invoices ADD COLUMN qr_code TEXT NOT NULL DEFAULT 'by_square'")


def _m13_travel(c: sqlite3.Connection) -> None:
    """Business trips and what the travellers get for them (see app/travel.py)."""
    c.execute("""
        CREATE TABLE travel_people (
            id       INTEGER PRIMARY KEY,
            name     TEXT NOT NULL,
            role     TEXT NOT NULL,             -- see travel.ROLES
            address  TEXT NOT NULL DEFAULT '',
            iban     TEXT NOT NULL DEFAULT '',
            archived INTEGER NOT NULL DEFAULT 0
        )""")
    c.execute("""
        CREATE TABLE travel_vehicles (
            id                  INTEGER PRIMARY KEY,
            person_id           INTEGER NOT NULL REFERENCES travel_people(id),  -- gets the compensation
            name                TEXT NOT NULL,
            plate               TEXT NOT NULL,
            kind                TEXT NOT NULL,             -- see travel_rules.VEHICLE_KINDS
            fuel                TEXT NOT NULL,
            norm                TEXT NOT NULL,             -- see travel_rules.NORMS
            consumption         TEXT NOT NULL,             -- per 100 km as in the vehicle document
            consumption_special TEXT NOT NULL DEFAULT '',
            agreed_on           TEXT NOT NULL DEFAULT '',  -- written agreement with the employer
            archived            INTEGER NOT NULL DEFAULT 0
        )""")
    c.execute("""
        CREATE TABLE travel_trips (
            id             INTEGER PRIMARY KEY,
            starts_at      TEXT NOT NULL,             -- local time, 2026-12-30T08:15
            ends_at        TEXT NOT NULL,
            origin         TEXT NOT NULL,
            destination    TEXT NOT NULL,
            purpose        TEXT NOT NULL,
            transport      TEXT NOT NULL,             -- see travel.TRANSPORT
            vehicle_id     INTEGER REFERENCES travel_vehicles(id),
            vehicle_json   TEXT NOT NULL DEFAULT '{}', -- snapshot of the vehicle when the trip was saved
            km             INTEGER NOT NULL DEFAULT 0,
            special_km     INTEGER NOT NULL DEFAULT 0, -- in town or on motorways, by the norm
            trailer        INTEGER NOT NULL DEFAULT 0,
            fuel_prices    TEXT NOT NULL DEFAULT '',   -- separated by a semicolon, the average is used; those of
                                                       -- the linked refuels when fuel_source is "receipt"
            fuel_source    TEXT NOT NULL DEFAULT '',
            country        TEXT NOT NULL DEFAULT '',   -- empty: only in Slovakia
            abroad_from    TEXT NOT NULL DEFAULT '',
            abroad_to      TEXT NOT NULL DEFAULT '',
            abroad_rate    TEXT NOT NULL DEFAULT '',   -- EUR a day
            pocket_percent TEXT NOT NULL DEFAULT '0',
            note           TEXT NOT NULL DEFAULT ''
        )""")
    c.execute("""
        CREATE TABLE travel_crew (
            trip_id   INTEGER NOT NULL REFERENCES travel_trips(id) ON DELETE CASCADE,
            person_id INTEGER NOT NULL REFERENCES travel_people(id),
            PRIMARY KEY (trip_id, person_id)
        )""")
    # One receipt often covers several trips, so it belongs to the vehicle. Never changed, only added or deleted.
    c.execute("""
        CREATE TABLE travel_refuels (
            id         INTEGER PRIMARY KEY,
            vehicle_id INTEGER NOT NULL REFERENCES travel_vehicles(id),
            fueled_on  TEXT NOT NULL,
            price      TEXT NOT NULL,             -- EUR for a litre, kg or kWh
            quantity   TEXT NOT NULL,
            filename   TEXT NOT NULL DEFAULT '',
            mime       TEXT NOT NULL DEFAULT '',
            sha256     TEXT NOT NULL DEFAULT '',
            data       BLOB NOT NULL DEFAULT x'', -- as in travel_documents
            qr         TEXT NOT NULL DEFAULT ''
        )""")
    c.execute("""
        CREATE TABLE travel_trip_refuels (
            trip_id   INTEGER NOT NULL REFERENCES travel_trips(id) ON DELETE CASCADE,
            refuel_id INTEGER NOT NULL REFERENCES travel_refuels(id),
            PRIMARY KEY (trip_id, refuel_id)
        )""")
    c.execute("""
        CREATE TABLE travel_free_meals (
            trip_id   INTEGER NOT NULL,
            person_id INTEGER NOT NULL,
            day       TEXT NOT NULL,
            meal      TEXT NOT NULL,             -- see travel_rules.MEALS
            PRIMARY KEY (trip_id, person_id, day, meal),
            FOREIGN KEY (trip_id, person_id) REFERENCES travel_crew(trip_id, person_id) ON DELETE CASCADE
        )""")
    c.execute("""
        CREATE TABLE travel_cars (               -- of the company, for the logbook (see app/logbook.py)
            id         INTEGER PRIMARY KEY,
            name       TEXT NOT NULL,
            plate      TEXT NOT NULL,
            vin        TEXT NOT NULL DEFAULT '',
            started_on TEXT NOT NULL,            -- since when the logbook is kept, and the odometer then
            started_km INTEGER NOT NULL,
            archived   INTEGER NOT NULL DEFAULT 0
        )""")
    c.execute("""
        CREATE TABLE travel_rides (              -- from A to B, a trip has at least two
            id          INTEGER PRIMARY KEY,
            car_id      INTEGER NOT NULL REFERENCES travel_cars(id),
            trip_id     INTEGER REFERENCES travel_trips(id) ON DELETE SET NULL,
            driver_id   INTEGER NOT NULL REFERENCES travel_people(id),
            starts_at   TEXT NOT NULL,           -- only a date when the time is not known, also ends_at
            ends_at     TEXT NOT NULL,
            origin      TEXT NOT NULL,
            destination TEXT NOT NULL,
            purpose     TEXT NOT NULL,
            km_start    INTEGER NOT NULL,        -- odometer
            km_end      INTEGER NOT NULL
        )""")
    c.execute("CREATE INDEX travel_rides_car ON travel_rides (car_id, starts_at)")
    c.execute("""
        CREATE TABLE travel_car_costs (          -- paid by the company and not on a trip, others are in travel_documents
            id        INTEGER PRIMARY KEY,
            car_id    INTEGER NOT NULL REFERENCES travel_cars(id),
            kind      TEXT NOT NULL,             -- see logbook.KINDS
            bought_on TEXT NOT NULL,
            amount    TEXT NOT NULL,             -- EUR with VAT
            net       TEXT NOT NULL DEFAULT '',  -- without VAT
            quantity  TEXT NOT NULL DEFAULT '',  -- of the fuel
            note      TEXT NOT NULL DEFAULT '',
            filename  TEXT NOT NULL DEFAULT '',
            mime      TEXT NOT NULL DEFAULT '',
            sha256    TEXT NOT NULL DEFAULT '',
            data      BLOB NOT NULL DEFAULT x'', -- as in travel_documents
            qr        TEXT NOT NULL DEFAULT ''
        )""")
    c.execute("""
        CREATE TABLE travel_documents (
            id        INTEGER PRIMARY KEY,
            trip_id   INTEGER NOT NULL REFERENCES travel_trips(id) ON DELETE CASCADE,
            kind      TEXT NOT NULL,             -- see travel.DOCUMENT_KINDS
            issued_on TEXT NOT NULL,
            amount    TEXT NOT NULL,             -- EUR
            person_id INTEGER REFERENCES travel_people(id), -- who paid it, NULL: the company
            car_id    INTEGER REFERENCES travel_cars(id),   -- also in the logbook of this company car, then with
            net       TEXT NOT NULL DEFAULT '',             -- the amount without VAT and
            quantity  TEXT NOT NULL DEFAULT '',             -- how much fuel
            note      TEXT NOT NULL DEFAULT '',
            filename  TEXT NOT NULL DEFAULT '',
            mime      TEXT NOT NULL DEFAULT '',
            sha256    TEXT NOT NULL DEFAULT '',
            data      BLOB NOT NULL DEFAULT x'', -- empty without a file, or when a backup had to leave it out
            qr        TEXT NOT NULL DEFAULT ''   -- eKasa code of the receipt, the same for every photo of it
        )""")
    c.execute("CREATE INDEX travel_documents_trip ON travel_documents (trip_id)")
    # Waiting to be assigned (see app/receipts.py). Then the file moves to travel_documents or travel_refuels.
    c.execute("""
        CREATE TABLE travel_receipts (
            id          INTEGER PRIMARY KEY,
            uploaded_at TEXT NOT NULL DEFAULT (datetime('now')),
            person_id   INTEGER REFERENCES travel_people(id), -- who paid it, NULL: the company
            state       TEXT NOT NULL DEFAULT 'new',  -- new, read, failed
            error       TEXT NOT NULL DEFAULT '',
            found_json  TEXT NOT NULL DEFAULT '{}',   -- what AI read
            codes_json  TEXT NOT NULL DEFAULT '[]',   -- eKasa codes found on the file
            crop        TEXT NOT NULL DEFAULT '',     -- left,top,right,bottom in pixels of the photo, only that part is kept
            parts       INTEGER NOT NULL DEFAULT 1,   -- how many receipts the file showed, each has its own row
            filename    TEXT NOT NULL,
            mime        TEXT NOT NULL,
            sha256      TEXT NOT NULL UNIQUE,         -- with #2, #3… for the further receipts of one file
            data        BLOB NOT NULL                 -- as in travel_documents
        )""")
    c.execute("""
        CREATE TABLE travel_rates (
            id         INTEGER PRIMARY KEY,
            valid_from TEXT NOT NULL UNIQUE,
            meals_5    TEXT NOT NULL,
            meals_12   TEXT NOT NULL,
            meals_18   TEXT NOT NULL,
            car        TEXT NOT NULL,
            motorcycle TEXT NOT NULL,
            source     TEXT NOT NULL DEFAULT ''
        )""")
    c.execute("""
        CREATE TABLE travel_plans (              -- regular trips, kept for the next month (see app/travel_plans.py)
            id            INTEGER PRIMARY KEY,
            settings_json TEXT NOT NULL
        )""")
    c.execute("""
        CREATE TABLE travel_routes (             -- frequent ones, they only prefill a new trip
            id          INTEGER PRIMARY KEY,
            priority    INTEGER NOT NULL,        -- see travel.PRIORITIES
            origin      TEXT NOT NULL,
            destination TEXT NOT NULL,
            purpose     TEXT NOT NULL DEFAULT '',
            vehicle_id  INTEGER REFERENCES travel_vehicles(id) ON DELETE SET NULL,
            km          INTEGER NOT NULL DEFAULT 0, -- there and back
            special_km  INTEGER NOT NULL DEFAULT 0
        )""")
    c.execute("""
        CREATE TABLE travel_closed_months (
            month     TEXT PRIMARY KEY,          -- 2026-12
            closed_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""")


def _autoincrement(c: sqlite3.Connection, table: str) -> None:
    """Rebuild the table so that it never uses an id again."""
    # Keep the original column order, constraints and explicit indexes. init disables cascades.
    schema = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
    indexes = c.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                        (table,)).fetchall()
    columns = schema[schema.index("("):]
    if "INTEGER PRIMARY KEY," not in columns:
        raise RuntimeError(f"Neočakávaná schéma tabuľky {table}.")
    c.execute("CREATE TABLE stable_ids " + columns.replace("INTEGER PRIMARY KEY,", "INTEGER PRIMARY KEY AUTOINCREMENT,", 1))
    c.execute(f"INSERT INTO stable_ids SELECT * FROM {table}")
    c.execute(f"DROP TABLE {table}")
    c.execute(f"ALTER TABLE stable_ids RENAME TO {table}")
    for index in indexes:
        c.execute(index[0])


def _m14_stable_ids(c: sqlite3.Connection) -> None:
    """A form or a delayed response must never target a replacement record after deletion."""
    for table in ("partners", "invoices", "invoice_payments", "received_documents", "received_payments",
                  "travel_trips", "travel_receipts", "travel_rides", "travel_documents",
                  "travel_car_costs", "travel_refuels", "travel_people", "travel_vehicles", "travel_cars",
                  "travel_routes", "travel_rates", "travel_plans"):
        _autoincrement(c, table)
    # Preserve amounts in months already closed in development builds of 2.4.
    c.execute("ALTER TABLE travel_closed_months ADD COLUMN daily_rounding INTEGER NOT NULL DEFAULT 0")
    c.execute("UPDATE travel_closed_months SET daily_rounding = 1")
    c.execute("CREATE TABLE payment_submissions (token TEXT PRIMARY KEY) WITHOUT ROWID")


def _m15_travel_countries(c: sqlite3.Connection) -> None:
    """Trips abroad through more countries, each with its rate."""
    # [{country, entered, rate, currency, exchange}] in order, exchange: units of the currency for 1 EUR.
    # travel_trips.country stays as the country of the destination, abroad_to as the return to Slovakia.
    c.execute("ALTER TABLE travel_trips ADD COLUMN stays_json TEXT NOT NULL DEFAULT '[]'")
    for r in c.execute("SELECT id, country, abroad_from, abroad_rate FROM travel_trips WHERE country != ''").fetchall():
        c.execute("UPDATE travel_trips SET stays_json = ? WHERE id = ?", (json.dumps(
            [{"country": r[1], "entered": r[2], "rate": r[3], "currency": "EUR", "exchange": "1"}], ensure_ascii=False), r[0]))
    c.execute("ALTER TABLE travel_trips DROP COLUMN abroad_from")
    c.execute("ALTER TABLE travel_trips DROP COLUMN abroad_rate")
    c.execute("ALTER TABLE travel_routes ADD COLUMN country TEXT NOT NULL DEFAULT ''")  # of the destination
    for r in c.execute("SELECT id, settings_json FROM travel_plans").fetchall():
        values = json.loads(r[1])
        if values.pop("foreign", "") != "1":
            values["country"] = ""
        values["abroad_rate"] = ""  # was in EUR, now it is in the currency of the country and filled in
        c.execute("UPDATE travel_plans SET settings_json = ? WHERE id = ?", (json.dumps(values, ensure_ascii=False), r[0]))


def _m16_route_times(c: sqlite3.Connection) -> None:
    """Usual times of a frequent route (HH:MM), empty when the user did not fill them in."""
    for column in ("leaves_at", "returns_at", "border_out", "border_back"):
        c.execute(f"ALTER TABLE travel_routes ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")


def _m17_history(c: sqlite3.Connection) -> None:
    """Journal of changes (see app/journal.py), its triggers are added by init."""
    journal.create_tables(c)
    for table in ("invoice_items", "bank_transactions"):  # an undo returns the original ids, they must stay free
        _autoincrement(c, table)


def _m18_tasks(c: sqlite3.Connection) -> None:
    c.execute("""
        CREATE TABLE tasks (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            text       TEXT NOT NULL,
            created_at TEXT NOT NULL,            -- local time
            done_at    TEXT NOT NULL DEFAULT ''  -- empty: open
        )""")


def claim_payment(c: sqlite3.Connection, token: str | None) -> None:
    """Claim the form in the same transaction as the manual payment, even if later deleted."""
    if token is None:  # internal calls without a browser
        return
    if len(token) != 32 or any(ch not in "0123456789abcdef" for ch in token):
        raise ValueError("Obnov stránku a zadaj úhradu znova.")
    if not c.execute("INSERT OR IGNORE INTO payment_submissions VALUES (?)", (token,)).rowcount:
        raise ValueError("Tento formulár už bol odoslaný. Skontroluj úhrady na doklade.")


MIGRATIONS = [_m1_base_schema, _m2_profiles, _m3_one_profile_per_file, _m4_invoice_payments, _m5_assets,
              _m6_deleted_numbers, _m7_vat_regime, _m8_bank_transactions, _m9_peppol_documents, _m10_received_documents,
              _m11_pdf_language, _m12_qr_code, _m13_travel, _m14_stable_ids, _m15_travel_countries,
              _m16_route_times, _m17_history, _m18_tasks]


def _backup(path: Path) -> Path:
    dest = path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}")
    src, out = sqlite3.connect(path), sqlite3.connect(dest)
    try:
        src.backup(out)
    finally:
        src.close()
        out.close()
    return dest


_ready: set[Path] = set()


def init(path: Path, *, cache: bool = True) -> None:
    """Bring the database up to the newest schema version. An existing file is
    copied aside before the first pending migration runs."""
    path = path.resolve()
    if path in _ready and path.exists():
        return
    existed = path.exists() and path.stat().st_size > 0
    conn = connect(path)
    conn.isolation_level = None  # manual transactions; PRAGMA foreign_keys needs that
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(f"{path.name} je z novšej verzie aplikácie (schéma {version})")
        if version == len(MIGRATIONS):
            if not journal.is_installed(conn):
                conn.execute("BEGIN IMMEDIATE")
                journal.install(conn)
                conn.execute("COMMIT")
            if cache:
                _ready.add(path)
            return
        conn.execute("PRAGMA foreign_keys = OFF")  # table rebuilds must not cascade
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RuntimeError(f"{path.name} je z novšej verzie aplikácie (schéma {version})")
            if existed and version < len(MIGRATIONS):
                _backup(path)
            journal.remove(conn)  # a migration is not a change made by the user
            for n, migrate in enumerate(MIGRATIONS[version:], version + 1):
                migrate(conn)
                if bad := conn.execute("PRAGMA foreign_key_check").fetchall():
                    raise RuntimeError(f"Migrácia {n} porušila cudzie kľúče: {[tuple(r) for r in bad]}")
                conn.execute(f"PRAGMA user_version = {n}")
            journal.install(conn)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        if cache:
            _ready.add(path)
    finally:
        conn.close()


# ---------- settings (own company of the current profile) ----------

DEFAULT_SETTINGS: dict[str, str] = {
    "company_name": "",
    "company_street": "",
    "company_city": "",
    "company_zip": "",
    "company_country": "SK",
    "company_ico": "",
    "company_dic": "",
    "company_ic_dph": "",
    "company_register": "",      # e.g. "Zapísaný v OR OS Bratislava I, oddiel Sro, vložka č. ..."
    "company_email": "",
    "company_phone": "",
    "company_web": "",
    "bank_name": "",
    "iban": "",
    "bic": "",
    "issued_by": "",
    "number_format": "{RRRR}{C:4}",
    "default_due_days": "14",
    "default_vat_rate": "23",
    "default_note": "",
    "default_footer": "",
    "email_subject": "Faktúra {cislo}",
    "email_body": (
        "Dobrý deň,\n\nv prílohe Vám posielam faktúru č. {cislo} na sumu {suma} "
        "so splatnosťou {splatnost}.\n\nS pozdravom\n{firma}"
    ),
    "email_subject_de": "Rechnung {cislo}",
    "email_body_de": (
        "Guten Tag,\n\nanbei erhalten Sie die Rechnung Nr. {cislo} über {suma}, "
        "fällig am {splatnost}.\n\nMit freundlichen Grüßen\n{firma}"
    ),
    "email_subject_en": "Invoice {cislo}",
    "email_body_en": (
        "Hello,\n\nplease find attached invoice No. {cislo} for {suma}, "
        "due on {splatnost}.\n\nKind regards\n{firma}"
    ),
    "email_provider": "smtp",
    "smtp_host": "",
    "smtp_port": "587",
    "smtp_user": "",
    "smtp_security": "starttls",  # starttls | ssl | none
    "smtp_from": "",
    "smtp_bcc": "",
    "travel_pocket_percent": "0",  # offered for a new trip abroad
    "license_notice_hidden": "",  # year whose turnover notice the user has hidden
}


def get_settings() -> dict[str, str]:
    with tx() as c:
        rows = c.execute("SELECT key, value FROM settings").fetchall()
    s = dict(DEFAULT_SETTINGS)
    s.update({r["key"]: r["value"] for r in rows})
    return s


# ---------- assets (binary files of the current profile) ----------

def get_asset(name: str) -> tuple[str, bytes, str] | None:
    """(mime, data, updated_at) or None."""
    with tx() as c:
        r = c.execute("SELECT mime, data, updated_at FROM assets WHERE name = ?", (name,)).fetchone()
    return (r["mime"], bytes(r["data"]), r["updated_at"]) if r else None


def set_asset(name: str, mime: str, data: bytes) -> None:
    with tx() as c:
        c.execute("INSERT INTO assets (name, mime, data) VALUES (?, ?, ?) "
                  "ON CONFLICT(name) DO UPDATE SET mime = excluded.mime, data = excluded.data, "
                  "updated_at = datetime('now')", (name, mime, data))


def delete_asset(name: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM assets WHERE name = ?", (name,))


def save_settings(values: dict[str, str]) -> None:
    with tx() as c:
        for k, v in values.items():
            if k in DEFAULT_SETTINGS:
                c.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (k, v.strip()),
                )


def supplier_snapshot(s: dict[str, str]) -> dict[str, str]:
    keys = [k for k in s if k.startswith("company_")] + ["bank_name", "iban", "bic", "issued_by"]
    return {k: s[k] for k in keys}


def dumps(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False)
