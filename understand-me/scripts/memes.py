#!/usr/bin/env python3
"""Сборка и проверка реестра мемов.

    memes.py build [--cases]   # рабочий вид в stdout (--cases — с "Где всплыло")
    memes.py list              # короткий список: имя, статус, суть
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
    return [(p, *parse(p)) for p in sorted(dirpath.glob("*.md"))]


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
    seen = {}
    for path, name, fields in load(dirpath):
        essence = re.sub(r"\W+", " ", fields.get("Суть", "").lower()).strip()
        if not essence:
            continue
        if essence in seen:
            print(f"{path.name}: «{name}» — дубль «Суть» с «{seen[essence]}»")
            errors += 1
        else:
            seen[essence] = name
    if errors:
        print(f"\nвсего ошибок: {errors}")
        return 1
    print("ок")
    return 0


def build(dirpath: Path, with_cases: bool) -> str:
    alive, dead = [], []
    for path, name, fields in load(dirpath):
        if fields.get("Статус") == ARCHIVED:
            dead.append(f"- {name} — {fields.get('Причина', 'причина не записана')}")
            continue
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
        alive.append("\n".join(lines))
    out = ["# Мемы", ""]
    out.append("\n\n".join(alive) if alive else "_пока пусто_")
    if dead:
        out += ["", "## Архив", ""] + dead
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["build", "list", "check"])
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
    print(build(dirpath, args.cases), end="")


if __name__ == "__main__":
    main()
