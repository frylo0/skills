"""Postponed chats: one human note per session under <project>/.tmp/stat/.

The session id lives in the file name, the note is the first line. Discovery
walks project roots known to the database, so there is no global index file:
the file is the truth and the project directory is the index.
"""
from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import db

SUBDIR = Path(".tmp") / "stat"
FILE_RE = re.compile(r"^postponed-(ses_[A-Za-z0-9]+)\.md$")


@dataclass
class Postponed:
    sid: str
    path: Path
    project: str
    text: str
    mtime: int


def current_session() -> str | None:
    return os.environ.get("OPENCODE_SESSION_ID") or None


def note_path(root: str | Path, sid: str) -> Path:
    return Path(root) / SUBDIR / f"postponed-{sid}.md"


def _resolve(c: sqlite3.Connection, sid: str) -> dict | None:
    info = db.session_info(c, sid)
    if info:
        return info
    hits = [
        row[0]
        for row in c.execute(
            "select id from session_v2 where substr(id, 1, ?) = ? limit 5",
            (len(sid), sid),
        )
    ]
    if len(hits) == 1:
        return db.session_info(c, hits[0])
    if hits:
        raise SystemExit(
            f"stat-oc: {sid!r} matches {len(hits)} sessions; use a longer id"
        )
    return None


def write(c: sqlite3.Connection, sid: str, text: str = "") -> Path:
    """Write the note for one chat. A child chat is stored under its root."""
    info = _resolve(c, sid)
    if not info:
        raise SystemExit(f"stat-oc: no session {sid!r} in the database")

    root_sid = str(info["root"])
    root = info.get("worktree")
    if not root:
        raise SystemExit(f"stat-oc: cannot find the project root for {sid!r}")

    body = (text or "").strip() or str(info.get("title") or "").strip() or "(без описания)"
    path = note_path(root, root_sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body + "\n", encoding="utf-8")
    return path


def _read_note(path: Path) -> str:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in raw.splitlines():
        line = line.strip()
        if line:
            return line.lstrip("#").strip()
    return ""


def discover(roots: list[str]) -> list[Postponed]:
    """All note files under the given project roots, newest first."""
    found: dict[str, Postponed] = {}
    for root in roots:
        directory = Path(root) / SUBDIR
        if not directory.is_dir():
            continue
        for path in directory.glob("postponed-*.md"):
            match = FILE_RE.match(path.name)
            if not match:
                continue
            sid = match.group(1)
            if sid in found:
                continue
            try:
                mtime = int(path.stat().st_mtime)
            except OSError:
                continue
            found[sid] = Postponed(
                sid=sid,
                path=path,
                project=str(root),
                text=_read_note(path),
                mtime=mtime,
            )
    return sorted(found.values(), key=lambda p: -p.mtime)


def descendants(rows: list[dict], root_ids: set[str]) -> list[str]:
    """Session ids of the marked roots plus every subagent below them."""
    wanted = set(root_ids)
    changed = True
    while changed:
        changed = False
        for row in rows:
            parent = row.get("parent_id")
            if parent in wanted and row["id"] not in wanted:
                wanted.add(row["id"])
                changed = True
    return [row["id"] for row in rows if row["id"] in wanted]
