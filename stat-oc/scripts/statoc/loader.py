"""Load sessions, messages and tool parts from the database."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field


@dataclass
class Session:
    id: str
    project_id: str
    parent_id: str | None
    directory: str
    title: str
    agent: str | None
    model: str | None
    time_created: int
    time_updated: int
    messages: list[dict] = field(default_factory=list)
    parts: dict[str, list[dict]] = field(default_factory=dict)
    initial_values: dict | None = None

    @property
    def root_id(self) -> str:
        return self.parent_id or self.id


def _chunks(seq: list[str], size: int = 400):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def session_rows(c: sqlite3.Connection) -> list[dict]:
    cols = (
        "id, project_id, parent_id, directory, title, agent, model, "
        "time_created, time_updated"
    )
    return [dict(r) for r in c.execute(f"select {cols} from session_v2")]


def _load_messages(c: sqlite3.Connection, ids: list[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {sid: [] for sid in ids}
    for chunk in _chunks(ids):
        marks = ",".join("?" * len(chunk))
        sql = (
            "select id, session_id, type, time_created, data from session_message "
            f"where session_id in ({marks}) order by time_created"
        )
        for row in c.execute(sql, chunk):
            try:
                data = json.loads(row["data"])
            except (TypeError, ValueError):
                continue
            out[row["session_id"]].append(
                {"id": row["id"], "type": row["type"], "created": row["time_created"], "data": data}
            )
    return out


def _load_parts(c: sqlite3.Connection, ids: list[str]) -> dict[str, dict[str, list[dict]]]:
    out: dict[str, dict[str, list[dict]]] = {sid: {} for sid in ids}
    for chunk in _chunks(ids):
        marks = ",".join("?" * len(chunk))
        sql = (
            "select session_id, message_id, type, time_created, time_updated, data "
            f"from session_part where session_id in ({marks}) and type='tool'"
        )
        for row in c.execute(sql, chunk):
            try:
                data = json.loads(row["data"])
            except (TypeError, ValueError):
                continue
            data["_created"] = row["time_created"]
            data["_updated"] = row["time_updated"]
            out[row["session_id"]].setdefault(row["message_id"], []).append(data)
    return out


def _load_instruction_state(c: sqlite3.Connection, ids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for chunk in _chunks(ids):
        marks = ",".join("?" * len(chunk))
        sql = f"select session_id, initial_values from instruction_state where session_id in ({marks})"
        for row in c.execute(sql, chunk):
            try:
                out[row["session_id"]] = json.loads(row["initial_values"]) or {}
            except (TypeError, ValueError):
                continue
    return out


def load_blobs(c: sqlite3.Connection, caps: dict[str, bool]) -> dict[str, str]:
    if not caps.get("instruction_blob"):
        return {}
    out: dict[str, str] = {}
    for row in c.execute("select hash, value from instruction_blob"):
        if row["value"]:
            out[row["hash"]] = row["value"]
    return out


def load_sessions(c: sqlite3.Connection, caps: dict[str, bool], ids: list[str]) -> list[Session]:
    rows = [r for r in session_rows(c) if r["id"] in set(ids)]
    if not rows:
        return []

    messages = _load_messages(c, ids)
    parts = _load_parts(c, ids) if caps.get("session_part") else {sid: {} for sid in ids}
    states = _load_instruction_state(c, ids) if caps.get("instruction_state") else {}

    out = []
    for r in rows:
        out.append(
            Session(
                id=r["id"],
                project_id=r["project_id"],
                parent_id=r["parent_id"],
                directory=r["directory"] or "",
                title=r["title"] or "(untitled)",
                agent=r["agent"],
                model=r["model"],
                time_created=r["time_created"],
                time_updated=r["time_updated"],
                messages=messages.get(r["id"], []),
                parts=parts.get(r["id"], {}),
                initial_values=states.get(r["id"]),
            )
        )
    return out
