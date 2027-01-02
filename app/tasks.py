"""Tasks of a company: short notes of what is to be done."""

from __future__ import annotations

from datetime import datetime

from . import db

STATES = {"open": "Otvorené", "done": "Hotové"}


def _text(value: str) -> str:
    text = value.replace("\r\n", "\n").strip()
    if not text:
        raise ValueError("Napíš text úlohy")
    return text


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def find(state: str) -> list[dict]:
    """Open tasks from the newest, done ones from the last finished."""
    where, order = ("done_at != ''", "done_at DESC, id DESC") if state == "done" else ("done_at = ''", "id DESC")
    with db.tx() as c:
        return [dict(r) for r in c.execute(f"SELECT * FROM tasks WHERE {where} ORDER BY {order}")]


def count_open() -> int:
    with db.tx() as c:
        return c.execute("SELECT count(*) FROM tasks WHERE done_at = ''").fetchone()[0]


def add(text: str) -> int:
    with db.tx() as c:
        return c.execute("INSERT INTO tasks (text, created_at) VALUES (?, ?)", (_text(text), _now())).lastrowid


def _change(sql: str, values: tuple) -> None:
    with db.tx() as c:
        if not c.execute(sql, values).rowcount:
            raise LookupError("Úloha neexistuje")


def update(task_id: int, text: str) -> None:
    _change("UPDATE tasks SET text = ? WHERE id = ?", (_text(text), task_id))


def set_done(task_id: int, done: bool) -> None:
    """A task finished twice, e.g. from two tabs, keeps the first time."""
    _change("UPDATE tasks SET done_at = CASE WHEN ? THEN coalesce(nullif(done_at, ''), ?) ELSE '' END WHERE id = ?",
            (done, _now(), task_id))


def delete(task_id: int) -> None:
    _change("DELETE FROM tasks WHERE id = ?", (task_id,))
