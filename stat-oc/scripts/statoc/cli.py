"""CLI: parse arguments, pick scope, run rules, print the report."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

from . import db, loader, report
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


def list_projects(c) -> None:
    sql = (
        "select coalesce(p.worktree, p.id) as worktree, count(s.id) as n, "
        "coalesce(sum(s.cost),0) as cost "
        "from project p left join session_v2 s on s.project_id = p.id "
        "group by worktree order by n desc"
    )
    for row in c.execute(sql):
        print(f"{row['n']:5}  {usd(float(row['cost'])):>9}  {row['worktree']}")


def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    c = db.connect(args.db)
    caps = db.capabilities(c)

    if args.list_projects:
        list_projects(c)
        return

    ids, label, project_hint = resolve_ids(c, args)
    if not ids:
        raise SystemExit(f"stat-oc: no sessions in {label}. Try --all or --list-projects.")

    blobs = loader.load_blobs(c, caps)
    sessions = loader.load_sessions(c, caps, ids)
    metrics_all = [m for m in (session_metrics(s, blobs) for s in sessions) if m.steps]
    if not metrics_all:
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

    if not selected:
        raise SystemExit("stat-oc: no sessions match the filters")

    scope = build_scope(label, selected, prices, model_prices)
    findings = collect(scope, args.minute_rate)

    single = bool(args.session) or (
        len(scope.metrics) == 1
        and not (args.all or args.since or args.agent or args.model)
    )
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
    else:
        title = label
        subtitle = report.totals_line(scope)
        if not scope.priced:
            subtitle += " · цены нет: модели бесплатные"
        if args.since:
            subtitle += f" · за {args.since}"
        if args.agent:
            subtitle += f" · агент {args.agent}"
        if args.model:
            subtitle += f" · модель {args.model}"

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
        )
    )


if __name__ == "__main__":
    main(sys.argv[1:])
