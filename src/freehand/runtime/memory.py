"""Memory across sessions, for the benchmark in #1: none (the default), notes, or an event log.

`memory` in config.json picks the kind and `memory_path` the file, which every session of a project shares:

    notes    a text file the model may write; its contents open the first message of each new session
    events   an append-only SQLite database of every event: messages, commands with their full output, context
             edits, and the meter after each turn. Nothing is put into the context; the model queries it from bash.

Each kind adds one sentence to the prompt, so the arms of the benchmark differ by that sentence and nothing else.
Standard library only, Python 3.9: this directory is copied into benchmark containers.
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Any

KINDS = ("notes", "events")
NOTES_MAX_CHARS = 40000                # the same cap context_block puts on an AGENTS.md

SCHEMA = """CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  ts REAL NOT NULL,
  session TEXT NOT NULL,
  parent TEXT,
  turn INTEGER,
  kind TEXT NOT NULL,
  data TEXT NOT NULL
)"""

EVENTS_PROMPT = ("\nEvery event of this and earlier sessions in this project (messages, commands with their full "
                 "output, context edits, and the meter after each turn) is appended to the SQLite database {path}, "
                 "table events(id, ts, session, parent, turn, kind, data), where data is JSON; this session is "
                 "$FREEHAND_SESSION_ID. Query it whenever it helps.\n")
NOTES_PROMPT = ("\nYou may keep notes for later sessions in this project in {path}; whatever it holds is given to you "
                "at the start of each new session.\n")


def prompt(kind: Any, path: Any) -> str:
    """The sentence the prompt gains for *kind*, or "" for no memory."""
    if not path:
        return ""
    if kind == "events":
        return EVENTS_PROMPT.format(path=path)
    if kind == "notes":
        return NOTES_PROMPT.format(path=path)
    return ""


def notes_block(path: Any) -> str:
    """The notes, ready to open a session's first message; "" when there are none."""
    if not path:
        return ""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if not text:
        return ""
    if len(text) > NOTES_MAX_CHARS:
        text = text[:NOTES_MAX_CHARS] + f"\n…[truncated; full file: {path}]"
    return f'<notes path="{path}">\n{text}\n</notes>\n\n'


class EventLog:
    """One row per event. Only ever inserted into, from any thread or process: each write opens its own connection,
    and SQLite's lock (WAL, with a wait) lets several agents of one project write at once."""

    def __init__(self, path: Path | str, session: str, parent: str | None = None) -> None:
        self.path = Path(path)
        self.session = session
        self.parent = parent
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(SCHEMA)

    @contextlib.contextmanager
    def _connect(self) -> Any:
        db = sqlite3.connect(str(self.path), timeout=30)
        try:
            with db:                   # commits, or rolls back on an error
                yield db
        finally:
            db.close()

    def add(self, ts: float, turn: int, kind: str, data: dict[str, Any]) -> None:
        row = (ts, self.session, self.parent, turn, kind, json.dumps(data, ensure_ascii=False, default=str))
        with self._connect() as db:
            db.execute("INSERT INTO events (ts, session, parent, turn, kind, data) VALUES (?, ?, ?, ?, ?, ?)", row)
