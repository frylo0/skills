#!/usr/bin/env python3
"""Сборка и проверка реестра мемов.

    memes.py build [--cases]   # рабочий вид в bundle.md (--cases — в bundle-cases.md)
    memes.py list              # короткий список: имя, статус, суть
    memes.py show "Имя" ...    # полные карточки только выбранных мемов
    memes.py check             # проверить поля и статусы

По умолчанию папка ~/.config/opencode/memes, можно переопределить --dir.
"""

import argparse
import re
import sys
from pathlib import Path

FIELD_RE = re.compile(r"^\*\*([^*]+?):\*\*\s*(.*)$")

REQUIRED = ["Суть", "Когда", "Иначе боль", "Не про", "Где всплыло", "Статус", "Откуда"]
OPTIONAL = ["Повторов", "Причина", "Открыто"]

STATUSES = ["на своём опыте", "на чужом опыте", "на словах", "под вопросом", "устарел"]
SOURCES = [
    "из личного опыта",
    "из личного синтеза",
    "конфа",
    "коллега",
    "статья",
    "идея агента",
]
ARCHIVED = "устарел"

DEFAULT_DIR = Path("~/.config/opencode/memes")
BUNDLE = "bundle.md"
BUNDLE_CASES = "bundle-cases.md"
GENERATED = {BUNDLE, BUNDLE_CASES}


def parse(path: Path):
    """Возвращает (имя, поля). Имя — первая строка '# Имя' или имя файла."""
    text = path.read_text(encoding="utf-8")
    name = path.stem
    fields = {}
    current = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# ") and not fields and current is None:
            name = stripped[2:].strip()
            continue
        m = FIELD_RE.match(stripped)
        if m:
            current = m.group(1).strip()
            fields[current] = m.group(2).strip()
        elif current and stripped:
            fields[current] += " " + stripped
        else:
            current = None
    return name, fields


def load(dirpath: Path):
    if not dirpath.exists():
        return []
    return [
        (p, *parse(p))
        for p in sorted(dirpath.glob("*.md"))
        if p.name not in GENERATED
    ]


def check(dirpath: Path) -> int:
    errors = 0
    for path, name, fields in load(dirpath):
        where = f"{path.name}: {name}"
        for field in REQUIRED:
            if not fields.get(field):
                print(f"{where} — нет обязательного поля «{field}»")
                errors += 1
        status = fields.get("Статус")
        if status and status not in STATUSES:
            print(f"{where} — статус «{status}», а можно: {', '.join(STATUSES)}")
            errors += 1
        source = fields.get("Откуда")
        if source and source not in SOURCES:
            print(f"{where} — откуда «{source}», а можно: {', '.join(SOURCES)}")
            errors += 1
        if status == ARCHIVED and not fields.get("Причина"):
            print(f"{where} — устарел, но нет «Причина»")
            errors += 1
        for key in fields:
            if key not in REQUIRED and key not in OPTIONAL:
                print(f"{where} — неизвестное поле «{key}»")
                errors += 1
    if errors:
        print(f"\nвсего ошибок: {errors}")
        return 1
    print("ок")
    return 0


def render(name: str, fields: dict, with_cases: bool) -> str:
    if fields.get("Статус") == ARCHIVED:
        return f"## {name}\n**Статус:** устарел\n**Причина:** {fields.get('Причина', 'причина не записана')}"
    lines = [f"## {name}"]
    for key in REQUIRED + OPTIONAL:
        value = fields.get(key)
        if not value:
            continue
        if key == "Где всплыло" and not with_cases:
            continue
        if key == "Причина":
            continue
        lines.append(f"**{key}:** {value}")
    return "\n".join(lines)


def build(dirpath: Path, with_cases: bool) -> str:
    alive, dead = [], []
    for path, name, fields in load(dirpath):
        if fields.get("Статус") == ARCHIVED:
            dead.append(f"- {name} — {fields.get('Причина', 'причина не записана')}")
            continue
        alive.append(render(name, fields, with_cases))
    out = ["# Мемы", ""]
    out.append("\n\n".join(alive) if alive else "_пока пусто_")
    if dead:
        out += ["", "## Архив", ""] + dead
    return "\n".join(out) + "\n"


def show(dirpath: Path, queries: list, with_cases: bool) -> int:
    memes = load(dirpath)
    out, errors = [], []
    for query in queries:
        q = query.strip().casefold()
        if not q:
            continue
        exact = [m for m in memes if q in (m[1].casefold(), m[0].stem.casefold())]
        matches = exact or [
            m for m in memes
            if q in m[1].casefold() or q in m[0].stem.casefold()
        ]
        if not matches:
            errors.append(f"не найден мем: {query}")
        elif len(matches) > 1 and not exact:
            errors.append(f"неоднозначно «{query}»: " + ", ".join(m[1] for m in matches))
        else:
            _, name, fields = matches[0]
            out.append(render(name, fields, with_cases))
    if out:
        print("\n\n".join(out))
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["build", "list", "show", "check"])
    ap.add_argument("names", nargs="*", help="имена мемов для show")
    ap.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    ap.add_argument("--cases", action="store_true", help="включить «Где всплыло»")
    args = ap.parse_args()
    dirpath = args.dir.expanduser()

    if args.command == "check":
        sys.exit(check(dirpath))
    if args.command == "list":
        for path, name, fields in load(dirpath):
            print(f"- {name} · {fields.get('Статус', '?')} · {fields.get('Суть', '')}")
        return
    if args.command == "show":
        if not args.names:
            print("укажи имя мема: memes.py show \"Имя\" ...", file=sys.stderr)
            sys.exit(2)
        sys.exit(show(dirpath, args.names, args.cases))
    target = dirpath / (BUNDLE_CASES if args.cases else BUNDLE)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(build(dirpath, args.cases), encoding="utf-8")


if __name__ == "__main__":
    main()
