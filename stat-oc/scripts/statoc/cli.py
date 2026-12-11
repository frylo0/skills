"""CLI: parse arguments, pick scope, run rules, print the report."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

from . import db, loader, postponed, report
from .findings import collect, usd
from .metrics import build_scope, estimate_prices, session_metrics

SINCE_RE = re.compile(r"^(\d+)\s*([hdw])$")


def parse_since(value: str | None) -> int | None:
    if not value:
        return None
    value = value.strip().lower()
    m = SINCE_RE.match(value)
    if m:
        n = int(m.group(1))
        delta = {"h": timedelta(hours=n), "d": timedelta(days=n), "w": timedelta(weeks=n)}[m.group(2)]
        return int((datetime.now() - delta).timestamp() * 1000)
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m"):
        try:
            dt = datetime.strptime(value, fmt)
            if fmt == "%d.%m":
                dt = dt.replace(year=datetime.now().year)
            return int(dt.timestamp() * 1000)
        except ValueError:
            continue
    raise SystemExit(f"stat-oc: cannot parse --since {value!r} (use 7d, 24h, 2w or a date)")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="stat-oc",
        description="Find where an OpenCode project wastes money and time.",
    )
    p.add_argument("--project", help="path inside the project (default: current directory)")
    p.add_argument("--all", action="store_true", help="all projects")
    p.add_argument("--session", action="append", default=[], help="session id or id prefix")
    p.add_argument("--agent", help="only sessions of this agent")
    p.add_argument("--model", help="only sessions of this model id")
    p.add_argument("--since", help="take sessions active since: 7d, 24h, 2w or a date")
    p.add_argument("--db", help="path to opencode.db (default: ~/.local/share/opencode/opencode.db)")
    p.add_argument("--top", type=int, default=5, help="how many problems to show (default 5)")
    p.add_argument("--all-findings", action="store_true", help="show every finding")
    p.add_argument("--minute-rate", type=float, default=0.25, help="$ per minute, used to rank time vs money")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--list-projects", action="store_true", help="list projects with session counts")
    p.add_argument(
        "--postpone",
        nargs="?",
        const="",
        metavar="ID",
        help="remember a chat for later; no id means this chat",
    )
    p.add_argument("--text", help="one line for the postponed note (default: session title)")
    p.add_argument(
        "--postponed",
        action="store_true",
        help="analyze only chats marked with --postpone",
    )
    return p


def resolve_ids(c, args) -> tuple[list[str], str, str | None]:
    """Return (session ids, label, project path hint)."""
    rows = loader.session_rows(c)

    if args.session:
        ids: list[str] = []
        for prefix in args.session:
            hits = [r["id"] for r in rows if r["id"].startswith(prefix)]
            if not hits:
                raise SystemExit(f"stat-oc: no session starts with {prefix!r}")
            ids.extend(hits[:5])
        label = "сессия " + ", ".join(i[:12] for i in ids[:3])
        return sorted(set(ids)), label, None

    if args.all:
        return [r["id"] for r in rows], "все проекты", None

    root = Path(args.project or os.getcwd())
    project_ids = db.resolve_projects(c, str(root))
    if not project_ids:
        raise SystemExit(
            f"stat-oc: {root} is not inside a known OpenCode project.\n"
            "Use --list-projects to see them, or --all / --session."
        )
    wanted = set(project_ids)
    ids = [r["id"] for r in rows if r["project_id"] in wanted]
    return ids, db.project_label(c, project_ids[0]), str(root)


def resolve_postponed(c, args) -> tuple[list[str], str, list[postponed.Postponed]]:
    """Marked chats in scope plus every subagent below them."""
    rows = loader.session_rows(c)

    if args.all:
        roots = db.project_roots(c)
        label = "все проекты"
    else:
        root = Path(args.project or os.getcwd())
        project_ids = db.resolve_projects(c, str(root))
        if not project_ids:
            raise SystemExit(
                f"stat-oc: {root} is not inside a known OpenCode project.\n"
                "Use --list-projects to see them, or --postponed --all."
            )
        roots = []
        for project_id in project_ids:
            worktree = db.worktree_for_project(c, project_id)
            if worktree and worktree not in roots:
                roots.append(worktree)
        roots = roots or [str(root)]
        label = db.project_label(c, project_ids[0])

    marks = postponed.discover(roots)
    if not marks:
        raise SystemExit(f"stat-oc: нет отложенных чатов · {label}")

    ids = postponed.descendants(rows, {m.sid for m in marks})
    return ids, label, marks


def list_projects(c) -> None:
    sql = (
        "select coalesce(p.worktree, p.id) as worktree, count(s.id) as n, "
        "coalesce(sum(s.cost),0) as cost "
        "from project p left join session_v2 s on s.project_id = p.id "
        "group by worktree order by n desc"
    )
    for row in c.execute(sql):
        print(f"{row['n']:5}  {usd(float(row['cost'])):>9}  {row['worktree']}")


def _postponed_view(marks, metrics_all, selected, known_ids) -> list[dict]:
    """Mark rows for the report, keeping only what passed the filters."""
    by_root: dict[str, object] = {}
    for m in metrics_all:
        by_root.setdefault(m.root, m)
    shown = {m.root for m in selected}

    rows = []
    for mark in marks:
        in_db = mark.sid in known_ids
        if mark.sid in by_root and mark.sid not in shown:
            continue
        metric = by_root.get(mark.sid)
        rows.append(
            {
                "sid": mark.sid,
                "date": metric.started if metric else mark.mtime * 1000,
                "project": mark.project,
                "text": mark.text,
                "in_db": in_db,
            }
        )
    rows.sort(key=lambda row: -row["date"])
    return rows


def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    c = db.connect(args.db)
    caps = db.capabilities(c)

    if args.list_projects:
        list_projects(c)
        return

    if args.postpone is not None:
        sid = args.postpone.strip() or postponed.current_session()
        if not sid:
            raise SystemExit(
                "stat-oc: --postpone needs a session id outside an OpenCode chat"
            )
        path = postponed.write(c, sid, args.text or "")
        print(f"Отложено: {path}")
        return

    marks: list[postponed.Postponed] = []
    if args.postponed:
        if args.session:
            raise SystemExit("stat-oc: use either --postponed or --session")
        ids, label, marks = resolve_postponed(c, args)
        project_hint = None
    else:
        ids, label, project_hint = resolve_ids(c, args)
        if not ids:
            raise SystemExit(f"stat-oc: no sessions in {label}. Try --all or --list-projects.")

    blobs = loader.load_blobs(c, caps)
    sessions = loader.load_sessions(c, caps, ids)
    metrics_all = [m for m in (session_metrics(s, blobs) for s in sessions) if m.steps]
    if not metrics_all and not marks:
        raise SystemExit("stat-oc: sessions have no assistant steps")

    prices, model_prices = estimate_prices(sessions)
    cutoff = parse_since(args.since)

    selected = []
    for m in metrics_all:
        if cutoff and m.ended < cutoff:
            continue
        if args.agent and m.agent != args.agent:
            continue
        if args.model and args.model not in m.model:
            continue
        selected.append(m)

    if not selected and not marks:
        raise SystemExit("stat-oc: no sessions match the filters")

    scope = build_scope(label, selected, prices, model_prices)
    findings = collect(scope, args.minute_rate)
    known_ids = {s.id for s in sessions}
    postponed_view = (
        _postponed_view(marks, metrics_all, selected, known_ids) if marks else None
    )
    if args.postponed and not postponed_view:
        raise SystemExit("stat-oc: no postponed sessions match the filters")

    single = bool(args.session) or (
        not args.postponed
        and len(scope.metrics) == 1
        and not (args.all or args.since or args.agent or args.model)
    )
    filters = ""
    if args.since:
        filters += f" · за {args.since}"
    if args.agent:
        filters += f" · агент {args.agent}"
    if args.model:
        filters += f" · модель {args.model}"

    if single:
        m = scope.metrics[0]
        title = m.title
        subtitle = " · ".join(
            [
                m.directory or "-",
                m.agent,
                report.date_short(m.started),
                f"{scope.steps} шагов",
                usd(scope.cost),
                "сессия " + m.sid[:16],
            ]
        )
    elif args.postponed:
        title = f"Отложенные — {label}"
        if scope.metrics:
            subtitle = report.totals_line(scope)
            if not scope.priced:
                subtitle += " · цены нет: модели бесплатные"
        else:
            subtitle = "_в базе нет ни одной из отложенных сессий_"
        subtitle += filters
    else:
        title = label
        subtitle = report.totals_line(scope)
        if not scope.priced:
            subtitle += " · цены нет: модели бесплатные"
        subtitle += filters

    if args.json:
        payload = {
            "scope": label,
            "totals": report.totals_for_json(scope),
            "findings": [
                {
                    "key": f.key,
                    "area": f.area,
                    "title": f.title,
                    "evidence": f.evidence,
                    "fix": f.fix,
                    "impact_usd": round(f.impact(args.minute_rate), 2),
                }
                for f in findings
            ],
        }
        if postponed_view:
            payload["postponed"] = postponed_view
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return

    print(
        report.render(
            scope,
            findings,
            title=title,
            subtitle=subtitle,
            top=args.top,
            show_all=args.all_findings,
            minute_rate=args.minute_rate,
            session=single,
            postponed=postponed_view,
        )
    )


if __name__ == "__main__":
    main(sys.argv[1:])
