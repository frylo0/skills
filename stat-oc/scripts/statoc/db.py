"""SQLite access. The only module that knows the OpenCode schema.

The database changes between OpenCode versions, so every table/column access
here is capability-checked: missing optional parts degrade the report instead
of crashing it.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

DEFAULT_DB = Path("~/.local/share/opencode/opencode.db")

REQUIRED_TABLES = ("session_v2", "session_message")
OPTIONAL_TABLES = (
    "session_part",
    "instruction_state",
    "instruction_blob",
    "project",
    "project_directory",
)


def connect(path: str | None = None) -> sqlite3.Connection:
    p = Path(path or DEFAULT_DB).expanduser()
    if not p.exists():
        raise SystemExit(f"stat-oc: database not found: {p}")
    c = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    return c


def capabilities(c: sqlite3.Connection) -> dict[str, bool]:
    tables = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
    missing = [t for t in REQUIRED_TABLES if t not in tables]
    if missing:
        raise SystemExit("stat-oc: unsupported OpenCode database, missing: " + ", ".join(missing))
    return {t: t in tables for t in OPTIONAL_TABLES}


def resolve_projects(c: sqlite3.Connection, cwd: str) -> list[str]:
    """All project ids whose worktree contains cwd (deepest match, all ids).

    OpenCode creates a new project id when its hashing changes, so one working
    copy can have several ids. All of them must be included.
    """
    rows: list[tuple[str, str]] = []
    try:
        rows += [(r[0], r[1]) for r in c.execute("select id, worktree from project")]
    except sqlite3.Error:
        pass
    try:
        rows += [(r[0], r[1]) for r in c.execute("select project_id, directory from project_directory")]
    except sqlite3.Error:
        pass

    here = Path(cwd).resolve()
    matches: list[tuple[int, str]] = []
    for pid, directory in rows:
        if not directory:
            continue
        root = Path(directory).resolve()
        if here == root or root in here.parents:
            matches.append((len(str(root)), pid))
    if not matches:
        return []
    best = max(length for length, _ in matches)
    return sorted({pid for length, pid in matches if length == best})


def project_label(c: sqlite3.Connection, project_id: str) -> str:
    try:
        row = c.execute("select worktree from project where id=?", (project_id,)).fetchone()
        if row and row[0]:
            return str(row[0])
    except sqlite3.Error:
        pass
    return project_id
