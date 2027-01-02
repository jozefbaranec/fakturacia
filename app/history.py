"""History of changes of a company for the user, and their undo (the recording is in app/journal.py).

An undo returns every row of a change to its previous state, or nothing at all. It is refused when a row has changed
since, when the change reached someone else (an e-mail, Peppol), and when the same edit would not be allowed by hand.
It is recorded like any other change, so it can be undone too."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from . import bank_payments, db, invoices, journal, languages, logbook, payment_qr, received, travel, vat
from . import travel_rules as rules
from .calc import dec, fmt_num, fmt_price
from .history_labels import ACTIONS, AREAS, COLUMNS, SETTINGS, TABLES, TECHNICAL

PAGE = 50
MAX_ENTRIES = 40  # shown in one change
MAX_TEXT = 200


@dataclass
class Row:
    """One record, from its state before the change to the one after it."""
    source: str
    key: str
    old: dict | None
    new: dict | None
    first_id: int
    last_id: int
    files: dict[str, int] = field(default_factory=dict)  # column: history_files.row_id with its original content

    @property
    def values(self) -> dict:
        return self.new or self.old

    @property
    def changed(self) -> list[str]:
        """Columns to return, also the quiet ones."""
        return [k for k in self.new if self.old[k] != self.new[k] or k in self.files] if self.old and self.new else []


@dataclass
class Entry:
    """Changed record as shown to the user."""
    label: str
    title: str
    kind: str  # added, removed, changed
    values: list[tuple[str, str, str]]  # column, before, after


@dataclass
class Change:
    id: int
    at: str
    label: str
    subject: str
    entries: list[Entry]
    hidden: int  # entries over the limit
    undone: bool
    problem: str  # why it cannot be undone, known without trying


# ---------- reading ----------

def _rows(c: sqlite3.Connection, change_id: int) -> list[Row]:
    found: dict[tuple[str, str], Row] = {}
    for r in c.execute("SELECT * FROM history_rows WHERE change_id = ? ORDER BY id", (change_id,)):
        old, new = (json.loads(r[k]) if r[k] is not None else None for k in ("old", "new"))
        row = found.get((r["source"], r["row_key"]))
        if row:
            row.new, row.last_id = new, r["id"]
        else:
            row = found[r["source"], r["row_key"]] = Row(r["source"], r["row_key"], old, new, r["id"], r["id"])
    for f in c.execute("SELECT f.row_id, f.name, r.source, r.row_key FROM history_files f JOIN history_rows r "
                       "ON r.id = f.row_id WHERE r.change_id = ? ORDER BY f.row_id", (change_id,)):
        row = found[f["source"], f["row_key"]]
        if row.old:  # a file of a record that did not exist before is not needed
            row.files.setdefault(f["name"], f["row_id"])
    return [r for r in found.values() if (r.old or r.new) and (r.files or r.old != r.new)]


def _state(c: sqlite3.Connection, table: journal.Table, key: str) -> dict | None:
    """The record now, in the form of the journal."""
    where = " AND ".join(f"{k} = ?" for k in table.key)
    found = c.execute(f"SELECT {table.json()} FROM {table.name} WHERE {where}", json.loads(key)).fetchone()
    return json.loads(found[0]) if found else None


class _Names:
    """Names of records that the rows refer to, also of the deleted ones."""

    def __init__(self, c: sqlite3.Connection):
        self.c, self.tables, self.known = c, journal.tables(c), {}

    def record(self, source: str, row_id) -> dict:
        if (source, row_id) not in self.known:
            key = json.dumps([row_id])
            found = _state(self.c, self.tables[source], key)
            if not found:
                last = self.c.execute("SELECT coalesce(new, old) FROM history_rows WHERE source = ? AND row_key = ? "
                                      "ORDER BY id DESC LIMIT 1", (source, key)).fetchone()
                found = json.loads(last[0]) if last else {}
            self.known[source, row_id] = found
        return self.known[source, row_id]

    def title(self, source: str, v: dict) -> str:
        """Which record it is, without the name of the table."""
        if not v:
            return ""
        match source:
            case "invoices" | "deleted_invoice_numbers":
                return v["number"]
            case "invoice_items":
                return _short(v["description"], 60)
            case "invoice_payments":
                return f"{_money(v['amount'])} {self.record('invoices', v['invoice_id']).get('currency', '')}".strip()
            case "received_payments":
                return f"{_money(v['amount'])} {self.record('received_documents', v['document_id']).get('currency', '')}".strip()
            case "received_documents":
                return " ".join(filter(None, (v["number"], v["supplier_name"])))
            case "bank_transactions":
                return f"{_money(v['amount'])} {v['currency']} {v['counterparty_name']}".strip()
            case "peppol_documents":
                return self.record("invoices", v["invoice_id"]).get("number", "")
            case "settings":
                return SETTINGS.get(v["key"], v["key"])
            case "travel_trips":
                return f"{v['origin']} – {v['destination']}, {_day(v['starts_at'][:10])}"
            case "travel_rides" | "travel_routes":
                return f"{v['origin']} – {v['destination']}" + (f", {_day(v['starts_at'][:10])}" if "starts_at" in v else "")
            case "travel_crew":
                return self.record("travel_people", v["person_id"]).get("name", "")
            case "travel_free_meals":
                person = self.record("travel_people", v["person_id"]).get("name", "")
                return f"{rules.MEALS.get(v['meal'], v['meal'])} {_day(v['day'])}, {person}"
            case "travel_trip_refuels":
                return self.title("travel_refuels", self.record("travel_refuels", v["refuel_id"]))
            case "travel_refuels":
                return f"{_day(v['fueled_on'])}, {fmt_num(dec(v['price']))} EUR"
            case "travel_documents" | "travel_car_costs":
                return f"{_kind(v['kind'])}, {_money(v['amount'])} EUR"
            case "tasks":
                return _short(" ".join(v["text"].split()), 60)
            case "travel_receipts":
                return v["filename"]
            case "travel_rates":
                return f"od {_day(v['valid_from'])}"
            case "travel_closed_months":
                return travel.month_label(v["month"])
            case "travel_people" | "travel_cars" | "travel_vehicles" | "partners":
                return v["name"]
        return ""

    def subject(self, row: Row) -> str:
        """The main record the row belongs to."""
        v = row.values
        for column, source in (("invoice_id", "invoices"), ("document_id", "received_documents"), ("trip_id", "travel_trips")):
            if v.get(column) is not None and row.source != source:
                found = self.title(source, self.record(source, v[column]))
                return f"{TABLES[source]} {found}".strip()
        if row.source in ("deleted_invoice_numbers", "settings", "assets"):
            return ""
        return f"{TABLES[row.source]} {self.title(row.source, v)}".strip()

    def value(self, source: str, column: str, value) -> str:
        if value is None or value == "":
            return "–"
        if column in _REFERENCES:
            target = _REFERENCES[column]
            return self.title(target, self.record(target, value)) or "zmazaný záznam"
        if column in ("archived", "ignored", "trailer"):
            return "áno" if value else "nie"
        if column == "data" or column == "xml":
            return f"{max(1, round(value / 1000))} kB" if value else "–"
        if column.endswith("_json"):
            return "zmenené"
        if column == "kind" and source in ("travel_documents", "travel_car_costs"):
            return _kind(value)
        if column in _PRICES | _NUMBERS:
            try:
                return (fmt_price if column in _PRICES else fmt_num)(dec(value))
            except ValueError:  # as the user wrote it
                return str(value)
        if column in _CHOICES:
            return _CHOICES[column].get(value, str(value))
        return _day(_short(str(value), MAX_TEXT))


_REFERENCES = {"partner_id": "partners", "person_id": "travel_people", "driver_id": "travel_people", "vehicle_id": "travel_vehicles",
               "car_id": "travel_cars", "trip_id": "travel_trips", "refuel_id": "travel_refuels", "bank_transaction_id": "bank_transactions"}
_PRICES = {"unit_price", "amount", "advance_amount", "net", "total", "payable"}
_NUMBERS = {"quantity", "vat_rate", "consumption", "consumption_special", "price", "meals_5", "meals_12", "meals_18", "car", "motorcycle",
            "pocket_percent"}
_CHOICES = {"role": travel.ROLES, "transport": travel.TRANSPORT, "fuel_source": travel.FUEL_SOURCES, "meal": rules.MEALS,
            "fuel": {k: v[0] for k, v in rules.FUELS.items()}, "vat_regime": {k: v.label for k, v in vat.REGIMES.items()},
            "pdf_language": {k: v.label for k, v in languages.LANGUAGES.items()},
            "priority": travel.PRIORITIES, "qr_code": payment_qr.FORMATS}


def _kind(kind: str) -> str:
    return logbook.KINDS.get(kind) or (travel.DOCUMENT_KINDS[kind].label if kind in travel.DOCUMENT_KINDS else kind)


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _money(text: str) -> str:
    return fmt_price(dec(text))


def _day(text: str) -> str:
    """Dates and times as on the other pages, anything else unchanged."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\d(T\d\d:\d\d(:\d\d)?)?", text):
        return text
    when = datetime.fromisoformat(text)
    return f"{when:%d.%m.%Y}" if len(text) == 10 else f"{when:%d.%m.%Y %H:%M}"


def _entries(rows: list[Row], names: _Names) -> list[Entry]:
    found, items = [], {}
    for r in rows:
        if r.source == "invoice_items":  # an edit replaces all of them, so they are compared by position
            for state in ("old", "new"):
                if values := getattr(r, state):
                    items.setdefault((values["invoice_id"], values["position"]), {})[state] = values
    pairs = [(r.source, r.old, r.new) for r in rows if r.source != "invoice_items"]
    pairs += [("invoice_items", v.get("old"), v.get("new")) for _, v in sorted(items.items())]
    for source, old, new in pairs:
        columns = [k for k in (new or old) if k not in TECHNICAL and (old is None or new is None or old[k] != new[k])]
        if source == "settings":
            columns = ["value"]
        if old and new:
            if not columns:
                continue
            values = [(COLUMNS.get(k, k), names.value(source, k, old[k]), names.value(source, k, new[k])) for k in columns]
        else:
            values = [(COLUMNS.get(k, k), names.value(source, k, old[k]) if old else "", names.value(source, k, new[k]) if new else "")
                      for k in columns if (new or old)[k] not in (None, "") and not k.endswith("_json")]
        found.append(Entry(TABLES.get(source, source), names.title(source, new or old),
                           "changed" if old and new else "added" if new else "removed", values))
    return found


def _label(c: sqlite3.Connection, change) -> str:
    """„Úprava faktúry“, an undo has the name of the original change."""
    times = 0
    while change["undoes"]:
        change, times = c.execute("SELECT * FROM history_changes WHERE id = ?", (change["undoes"],)).fetchone(), times + 1
    name = ACTIONS.get(change["action"], "Zmena údajov") if change["action"] else "Automatická zmena"
    return name if not times else f"{'Vrátené späť' if times % 2 else 'Znova vykonané'}: {name}"


def _view(c: sqlite3.Connection, change, names: _Names) -> Change:
    rows = _rows(c, change["id"])
    entries = _entries(rows, names)
    subjects = list(dict.fromkeys(filter(None, (names.subject(r) for r in rows))))
    subject = ", ".join(subjects[:3]) + (f" a ďalšie ({len(subjects) - 3})" if len(subjects) > 3 else "")
    return Change(change["id"], change["at"], _label(c, change), subject, entries[:MAX_ENTRIES], max(0, len(entries) - MAX_ENTRIES),
                  change["undone_by"] is not None, _problem(c, change, rows))


def find(area: str = "", page: int = 1) -> tuple[list[Change], bool]:
    """Changes from the newest, and whether there are older ones."""
    sources = AREAS[area][1] if area in AREAS else ()
    where = ("WHERE EXISTS (SELECT 1 FROM history_rows r WHERE r.change_id = h.id AND r.source IN "
             f"({', '.join('?' * len(sources))}))") if sources else ""
    with db.tx() as c:
        c.execute("BEGIN")
        found = c.execute(f"SELECT * FROM history_changes h {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                          (*sources, PAGE + 1, (page - 1) * PAGE)).fetchall()
        names = _Names(c)
        return [_view(c, change, names) for change in found[:PAGE]], len(found) > PAGE


def can_undo(change_id: int) -> bool:
    """For the button right after the change."""
    with db.tx() as c:
        change = c.execute("SELECT * FROM history_changes WHERE id = ?", (change_id,)).fetchone()
        return bool(change) and change["undone_by"] is None and not _problem(c, change, _rows(c, change_id))


# ---------- undo ----------

def _problem(c: sqlite3.Connection, change, rows: list[Row]) -> str:
    """Reasons that do not depend on later changes."""
    if not change["action"] or change["action"] == "/firmy/nova":
        return "Zmenu neurobil používateľ v tejto firme, preto sa nedá vrátiť."
    if change["version"] != c.execute("PRAGMA user_version").fetchone()[0]:
        return "Zmena je zo staršej verzie aplikácie s inou databázou, preto sa nedá vrátiť."
    if not rows:
        return "Zmena nič neupravila."
    deleted = {r.old["id"] for r in rows if r.source == "invoices" and not r.new}
    for r in rows:
        if r.source == "invoices" and r.old and r.new and r.old["sent_at"] != r.new["sent_at"]:
            return "Odoslaný e-mail sa nedá vziať späť."
        if r.source == "peppol_documents" and (r.new or r.old["invoice_id"] not in deleted):
            return "Odoslanie cez Peppol sa nedá vziať späť."
        if r.source == "received_documents" and not r.old and r.new["connector"] != received.FILE:
            return "Doklad od digitálneho poštára sa musí uchovať."
        if r.source == "bank_transactions" and not r.old and r.new["connector"] != bank_payments.FILE:
            return "Platby načítané z banky sa nedajú vrátiť. Nepotrebnú platbu môžeš odložiť."
    if c.execute("SELECT 1 FROM history_files f JOIN history_rows r ON r.id = f.row_id WHERE r.change_id = ? AND f.data IS NULL",
                 (change["id"],)).fetchone():
        return f"Súbor dokladu sa už neuchováva, po {journal.KEEP_FILES.days} dňoch sa maže."
    return ""


def undo(change_id: int) -> str:
    """Returns the name of the undone change. Raises LookupError and ValueError, then nothing has changed."""
    action = journal.current() or journal.Action(name="/historia/{change_id}/vratit")
    token = journal.begin(action)
    action.undoes = change_id
    try:
        with db.atomic(foreign_keys=False) as c:
            return _undo(c, change_id)
    except sqlite3.IntegrityError as e:
        raise ValueError("Vrátiť sa to nedá, medzitým pribudol záznam s rovnakým číslom alebo označením.") from e
    finally:
        journal.end(token)


def _undo(c: sqlite3.Connection, change_id: int) -> str:
    change = c.execute("SELECT * FROM history_changes WHERE id = ?", (change_id,)).fetchone()
    if not change:
        raise LookupError("Zmena neexistuje")
    if change["undone_by"] is not None:
        raise ValueError("Táto zmena je už vrátená.")
    rows, names = _rows(c, change_id), _Names(c)
    if problem := _problem(c, change, rows):
        raise ValueError(problem)
    for r in rows:
        _check_unchanged(c, names, r, change_id)
    _check_invoices(c, rows)
    months = _months(c, rows)
    for r in sorted(rows, key=lambda r: 0 if not r.old else 1 if r.new else 2):  # unique values have to be free first
        _restore(c, names.tables[r.source], r)
    for month in sorted(months | _months(c, rows)):
        travel.check_open(month)
    _check_rates(c, rows)
    _check_bank(c, rows)
    _check_copies(c, rows)
    for broken in c.execute("PRAGMA foreign_key_check"):  # table, rowid, parent, key
        raise ValueError(f"Vrátiť sa to nedá, prerušila by sa väzba medzi záznamami {TABLES.get(broken[0], broken[0])} "
                         f"a {TABLES.get(broken[2], broken[2])}. Najprv zmeň alebo zmaž záznam, ktorý s touto zmenou súvisí.")
    for r in rows:
        if r.source == "invoices" and not r.old:  # as in invoices.delete(), the number is not offered again
            c.execute("INSERT OR IGNORE INTO deleted_invoice_numbers (number, issue_date) VALUES (?, ?)",
                      (r.new["number"], r.new["issue_date"]))
    return _label(c, change)


def _check_unchanged(c: sqlite3.Connection, names: _Names, r: Row, change_id: int) -> None:
    now, quiet = _state(c, names.tables[r.source], r.key), journal.QUIET.get(r.source, set())
    if now and r.new:
        columns = [k for k in (r.changed if r.old else r.new) if k not in quiet]
        same = all(now[k] == r.new[k] for k in columns)
    else:
        same = not now and not r.new
    if same:
        return
    what = f"{TABLES.get(r.source, r.source)} {names.title(r.source, r.values)}".strip()
    later = c.execute("SELECT h.* FROM history_changes h JOIN history_rows r ON r.change_id = h.id WHERE r.source = ? AND r.row_key = ? "
                      "AND h.id > ? AND h.undone_by IS NULL ORDER BY h.id DESC LIMIT 1", (r.source, r.key, change_id)).fetchone()
    raise ValueError(f"Záznam „{what}“ sa odvtedy zmenil." + (
        f" Najprv vráť novšiu zmenu: {_label(c, later)}, {_day(later['at'])}." if later else ""))


def _restore(c: sqlite3.Connection, table: journal.Table, r: Row) -> None:
    where, key = " AND ".join(f"{k} = ?" for k in table.key), json.loads(r.key)
    if not r.old:
        c.execute(f"DELETE FROM {table.name} WHERE {where}", key)
        return

    def value(column: str):
        if column not in table.files:
            return r.old[column]
        if column in r.files:
            return c.execute("SELECT data FROM history_files WHERE row_id = ? AND name = ?", (r.files[column], column)).fetchone()[0]
        return b""
    if r.new:
        columns = r.changed
        c.execute(f"UPDATE {table.name} SET {', '.join(f'{k} = ?' for k in columns)} WHERE {where}", [*map(value, columns), *key])
    else:
        c.execute(f"INSERT INTO {table.name} ({', '.join(table.columns)}) VALUES ({', '.join('?' * len(table.columns))})",
                  [value(k) for k in table.columns])


# ---------- rules that hold for an edit by hand ----------

def _check_invoices(c: sqlite3.Connection, rows: list[Row]) -> None:
    for r in rows:
        if r.source == "invoice_items" or r.source == "invoices" and r.changed != ["pdf_language"]:
            invoices._check_unlocked(c, r.values["invoice_id" if r.source == "invoice_items" else "id"])
        if r.source == "invoices" and "currency" in r.changed and c.execute(
                "SELECT 1 FROM invoice_payments WHERE invoice_id = ?", (r.new["id"],)).fetchone():
            raise ValueError("Mena faktúry s evidovanými úhradami sa nedá zmeniť.")
        if r.source == "invoice_payments" and r.old and not r.new:
            for later in c.execute("SELECT old, new FROM history_rows WHERE source = 'invoices' AND row_key = ? AND id > ? "
                                   "AND old IS NOT NULL AND new IS NOT NULL", (json.dumps([r.old["invoice_id"]]), r.last_id)):
                if json.loads(later["old"])["currency"] != json.loads(later["new"])["currency"]:
                    raise ValueError("Mena faktúry sa odvtedy zmenila, úhrada by mala nesprávnu sumu.")


def _months(c: sqlite3.Connection, rows: list[Row]) -> set[str]:
    """Months of the trips, rides and costs as they are stored now."""
    trips, found = set(), set()
    for r in rows:
        if r.source == "travel_trips":
            trips.add(r.values["id"])
        elif r.source in ("travel_crew", "travel_free_meals", "travel_trip_refuels", "travel_documents"):
            trips.add(r.values["trip_id"])
        for source, column in (("travel_rides", "starts_at"), ("travel_car_costs", "bought_on")):
            if r.source == source:
                found |= {x[0][:7] for x in c.execute(f"SELECT {column} FROM {source} WHERE id = ?", (r.values["id"],))}
        if r.source == "travel_documents":
            found |= {x[0][:7] for x in c.execute("SELECT issued_on FROM travel_documents WHERE id = ? AND car_id IS NOT NULL",
                                                  (r.values["id"],))}
    for trip_id in trips:
        found |= {x[0][:7] for x in c.execute("SELECT ends_at FROM travel_trips WHERE id = ?", (trip_id,))}
    return found


def _check_rates(c: sqlite3.Connection, rows: list[Row]) -> None:
    changed = [r.values["valid_from"] for r in rows if r.source == "travel_rates"]
    if changed:
        travel._check_rates_open(min(changed))
        first = c.execute("SELECT min(starts_at) FROM travel_trips").fetchone()[0]
        if first and first[:10] < min(r.valid_from for r in travel.rates()):
            raise ValueError("Bez týchto sadzieb by sa niektoré cesty nedali vypočítať.")


def _check_bank(c: sqlite3.Connection, rows: list[Row]) -> None:
    """A bank payment released by the change may have been assigned to another invoice since."""
    for transaction_id in {r.old["bank_transaction_id"] for r in rows if r.source == "invoice_payments" and r.old} - {None}:
        total = c.execute("SELECT amount FROM bank_transactions WHERE id = ?", (transaction_id,)).fetchone()
        used = c.execute("SELECT amount FROM invoice_payments WHERE bank_transaction_id = ?", (transaction_id,))
        if total and sum((dec(p[0]) for p in used), Decimal(0)) > dec(total[0]):
            raise ValueError("Platba z banky je už priradená k inej faktúre. Najprv zruš to priradenie.")


def _check_copies(c: sqlite3.Connection, rows: list[Row]) -> None:
    for r in rows:
        if r.source in ("travel_refuels", "travel_car_costs") and r.old and not r.new and r.old["sha256"] and c.execute(
                f"SELECT 1 FROM {r.source} WHERE sha256 = ? AND id != ?", (r.old["sha256"], r.old["id"])).fetchone():
            raise ValueError("Tento doklad je už uložený znova.")
