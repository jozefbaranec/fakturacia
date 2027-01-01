"""Journal of changes: triggers copy every changed row of a company database into history_rows, in the same
transaction. Rows changed by one action of the user are one change, see app/history.py for showing and undoing it."""

from __future__ import annotations

import sqlite3
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

# Not a part of the accounting. A token of a submitted payment form must stay used even after an undo.
SKIPPED = {"payment_submissions", "history_changes", "history_rows", "history_files"}
# What the application does on its own. A change of these columns alone is not recorded, and it does not
# prevent the undo of an older change.
QUIET = {"received_documents": {"seen", "acknowledged"},
         "travel_receipts": {"state", "error", "found_json", "codes_json"}}
QUIET_SETTINGS = ("license_notice_hidden",)
KEEP_FILES = timedelta(days=90)  # a deleted or replaced file, then the change can no longer be undone
_PREFIX = "history_log_"


def create_tables(c: sqlite3.Connection) -> None:
    c.execute("""
        CREATE TABLE history_changes (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            at        TEXT NOT NULL,             -- local time
            action    TEXT NOT NULL,             -- route of the request, empty when the application did it on its own
            version   INTEGER NOT NULL,          -- of the schema, older rows do not fit into a newer one
            undoes    INTEGER REFERENCES history_changes(id),
            undone_by INTEGER REFERENCES history_changes(id)
        )""")
    c.execute("""
        CREATE TABLE history_rows (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            change_id INTEGER REFERENCES history_changes(id), -- NULL only inside of the transaction
            source    TEXT NOT NULL,             -- table
            row_key   TEXT NOT NULL,             -- JSON array of the primary key
            old       TEXT,                      -- JSON of the row, files only as their length; NULL: inserted
            new       TEXT                       -- NULL: deleted
        )""")
    c.execute("CREATE INDEX history_rows_change ON history_rows (change_id)")
    c.execute("CREATE INDEX history_rows_key ON history_rows (source, row_key)")
    c.execute("""
        CREATE TABLE history_files (             -- deleted and replaced ones
            row_id INTEGER NOT NULL REFERENCES history_rows(id) ON DELETE CASCADE,
            name   TEXT NOT NULL,                -- column
            data   BLOB,                         -- NULL: no longer kept
            PRIMARY KEY (row_id, name)
        )""")


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[str, ...]
    files: frozenset[str]  # columns with binary data
    key: tuple[str, ...]

    def json(self, prefix: str = "") -> str:
        """SQL expression of the whole row."""
        return "json_object(" + ", ".join(
            f"'{c}', " + (f"length({prefix}{c})" if c in self.files else f"{prefix}{c}") for c in self.columns) + ")"

    def json_key(self, prefix: str = "") -> str:
        return "json_array(" + ", ".join(prefix + c for c in self.key) + ")"


def tables(c: sqlite3.Connection) -> dict[str, Table]:
    found = {}
    for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                             "ORDER BY name").fetchall():
        if name not in SKIPPED:
            info = c.execute(f"PRAGMA table_info({name})").fetchall()  # cid, name, type, notnull, default, pk
            found[name] = Table(name, tuple(r[1] for r in info), frozenset(r[1] for r in info if r[2] == "BLOB"),
                                tuple(r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]))
    return found


def _exists(c: sqlite3.Connection) -> bool:
    """Not in a database that stopped at an older migration."""
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'history_rows'").fetchone())


def _triggers(c: sqlite3.Connection) -> dict[str, str]:
    found = {}
    if not _exists(c):
        return found
    for t in tables(c).values():
        watched = [col for col in t.columns if col not in QUIET.get(t.name, ())]
        for event, old, new in (("INSERT", "", "NEW."), ("UPDATE", "OLD.", "NEW."), ("DELETE", "OLD.", "")):
            when = []
            if event == "UPDATE":
                when.append("(" + " OR ".join(f"OLD.{col} IS NOT NEW.{col}" for col in watched) + ")")
            if t.name == "settings":
                when.append(f"{new or old}key NOT IN ({', '.join(repr(k) for k in QUIET_SETTINGS)})")
            body = [f"INSERT INTO history_rows (source, row_key, old, new) VALUES ('{t.name}', {t.json_key(old or new)}, "
                    f"{t.json(old) if old else 'NULL'}, {t.json(new) if new else 'NULL'});"]
            if old:
                for col in sorted(t.files):
                    changed = f" AND OLD.{col} IS NOT NEW.{col}" if new else ""
                    # of the row inserted right above
                    body.append(f"INSERT INTO history_files (row_id, name, data) SELECT id, '{col}', OLD.{col} FROM history_rows "
                                f"WHERE length(OLD.{col}) > 0{changed} ORDER BY id DESC LIMIT 1;")
            name = f"{_PREFIX}{t.name}_{event.lower()}"
            found[name] = (f"CREATE TRIGGER {name} AFTER {event} ON {t.name}"
                           + (f" WHEN {' AND '.join(when)}" if when else "") + " BEGIN " + " ".join(body) + " END")
    return found


def _installed(c: sqlite3.Connection) -> dict[str, str]:
    return {r[0]: r[1] for r in c.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
            if r[0].startswith(_PREFIX)}


def is_installed(c: sqlite3.Connection) -> bool:
    return _installed(c) == _triggers(c)


def install(c: sqlite3.Connection) -> None:
    """Triggers follow the schema, so a new table or column is recorded without any further work."""
    wanted = _triggers(c)
    if _installed(c) != wanted:
        remove(c)
        for sql in wanted.values():
            c.execute(sql)


def remove(c: sqlite3.Connection) -> None:
    """Before a change that is not to be recorded, such as a migration. Call install() afterwards."""
    for name in _installed(c):
        c.execute(f"DROP TRIGGER {name}")


# ---------- actions ----------

@dataclass
class Action:
    """What the user has just done. The request is known before its route, so the route is looked up at the end."""
    scope: dict = field(default_factory=dict)
    name: str = ""
    undoes: int | None = None
    changes: dict[Path, int] = field(default_factory=dict)  # already stored change of every company

    @property
    def label(self) -> str:
        return self.name or getattr(self.scope.get("route"), "path", "")


_action: ContextVar[Action | None] = ContextVar("fakturacia_action", default=None)


def begin(action: Action) -> Token:
    return _action.set(action)


def end(token: Token) -> None:
    _action.reset(token)


def current() -> Action | None:
    return _action.get()


def last_change(path: Path | None) -> int | None:
    """What the current request has changed."""
    action = _action.get()
    return action.changes.get(path.resolve()) if action and path else None


def collect(c: sqlite3.Connection) -> int | None:
    """Right before the commit: make one change of the recorded rows. Returns its id for committed()."""
    if not c.in_transaction or not _exists(c) or not c.execute("SELECT 1 FROM history_rows WHERE change_id IS NULL LIMIT 1").fetchone():
        return None
    action = _action.get() or Action()
    path = _path(c)
    change_id = action.changes.get(path)
    if change_id is None:
        now = datetime.now()
        change_id = c.execute(
            "INSERT INTO history_changes (at, action, version, undoes) VALUES (?, ?, ?, ?)",
            (now.isoformat(timespec="seconds"), action.label, c.execute("PRAGMA user_version").fetchone()[0],
             action.undoes)).lastrowid
        if action.undoes:
            c.execute("UPDATE history_changes SET undone_by = ? WHERE id = ?", (change_id, action.undoes))
            # an undone undo: the original change is valid again
            c.execute("UPDATE history_changes SET undone_by = NULL WHERE id = (SELECT undoes FROM history_changes WHERE id = ?)",
                      (action.undoes,))
        c.execute("UPDATE history_files SET data = NULL WHERE data IS NOT NULL AND (SELECT h.at FROM history_rows r "
                  "JOIN history_changes h ON h.id = r.change_id WHERE r.id = row_id) < ?",
                  ((now - KEEP_FILES).isoformat(timespec="seconds"),))
    c.execute("UPDATE history_rows SET change_id = ? WHERE change_id IS NULL", (change_id,))
    return change_id


def committed(c: sqlite3.Connection, change_id: int | None) -> None:
    """Only a stored change may get further rows of the same action."""
    if change_id is not None and (action := _action.get()):
        action.changes[_path(c)] = change_id


def _path(c: sqlite3.Connection) -> Path:
    return Path(c.execute("PRAGMA database_list").fetchone()[2]).resolve()
