"""Query commands for figma-boy: outline, find, slice, text, stats, list."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from . import figma_url, meta_xml, paths
from .render import RenderError, human_bytes, iter_visible_texts, render_slice


class QueryError(RuntimeError):
    """User-facing query error."""


def load_document(task, tmp_root=None) -> Tuple[dict, Path]:
    """Resolve task dir and load build/document.json.

    Returns (document, task_dir). Raises QueryError with a helpful hint when
    the task directory or built document is missing.
    """
    if task is None or str(task).strip() == "":
        raise QueryError("task name is empty")
    try:
        tr = paths.tmp_root(tmp_root)
        task_dir = paths.resolve_task_dir(str(task), tr)
    except ValueError as exc:
        raise QueryError(str(exc)) from exc
    if not task_dir.is_dir():
        raise QueryError(
            f"task directory not found: {task_dir}\n"
            f"  fetch it first: figma-boy fetch --url <figma-url> --task {task}"
        )
    doc_path = task_dir / paths.DOCUMENT_REL
    if not doc_path.is_file():
        raise QueryError(
            f"document not built: {doc_path}\n"
            f"  run: figma-boy build {task}"
        )
    try:
        doc = json.loads(doc_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise QueryError(f"failed to read {doc_path}: {exc}") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("nodes"), dict):
        raise QueryError(f"invalid document: {doc_path}")
    return doc, task_dir


def _resolve_node_id(doc: dict, node_id: Optional[str]) -> Optional[str]:
    if node_id is None:
        return None
    nodes = doc.get("nodes") or {}
    if node_id in nodes:
        return node_id
    try:
        normalized = figma_url.normalize_node_id(str(node_id))
    except Exception:
        normalized = str(node_id)
    if normalized in nodes:
        return normalized
    return None


def _clean_name(node: dict) -> str:
    name = str(node.get("name") or "")
    return re.sub(r"\s+", " ", name).strip()


def _flags(node: dict) -> List[str]:
    flags: List[str] = []
    if node.get("hidden"):
        flags.append("hidden")
    if not node.get("hasJsx"):
        flags.append("no-jsx")
    return flags


def format_child_line(node: dict) -> str:
    kids = node.get("childCount")
    if kids is None:
        kids = len(node.get("children") or [])
    line = (
        f"{node.get('id', '?')} | {node.get('kind') or 'element'} | "
        f"{human_bytes(node.get('bytes', 0))} | {kids} | {_clean_name(node)}"
    )
    flags = _flags(node)
    if flags:
        line += " | " + ",".join(flags)
    return line


def _child_lines(doc: dict, node: dict) -> Tuple[List[str], List[str]]:
    nodes = doc.get("nodes") or {}
    children = node.get("children") or []
    lines: List[str] = []
    missing: List[str] = []
    for cid in children:
        child = nodes.get(cid)
        if child is None:
            missing.append(str(cid))
            continue
        lines.append(format_child_line(child))
    return lines, missing


def _outline_header(node: dict, prefix: str = "outline") -> str:
    children = node.get("children") or []
    return (
        f"# {prefix} {node.get('id', '?')} {node.get('kind') or 'element'} "
        f"\"{_clean_name(node)}\" — {len(children)} children"
    )


def cmd_outline(args) -> int:
    try:
        doc, task_dir = load_document(getattr(args, "task", None), getattr(args, "tmp_root", None))
    except QueryError as exc:
        sys.stderr.write(f"figma-boy outline: {exc}\n")
        return 1
    requested = getattr(args, "node_id", None)
    if requested is None:
        node_id = doc.get("rootId")
        if not node_id or node_id not in (doc.get("nodes") or {}):
            sys.stderr.write("figma-boy outline: document has no valid root node\n")
            return 1
    else:
        node_id = _resolve_node_id(doc, requested)
        if node_id is None:
            sys.stderr.write(f"figma-boy outline: node not found: {requested}\n")
            sys.stderr.write(f"try: figma-boy outline {getattr(args, 'task', '')} [parent-id] or  figma-boy find {getattr(args, 'task', '')} <query>\n")
            return 1
    nodes = doc["nodes"]
    node = nodes[node_id]
    lines = [_outline_header(node)]
    child_lines, missing = _child_lines(doc, node)
    if not node.get("children"):
        lines.append("(no children)")
    lines.extend(child_lines)
    if missing:
        lines.append(f"(missing child ids: {', '.join(missing)})")
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def _snippet(text: str, limit: int = 120) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) > limit:
        return s[: max(0, limit - 3)] + "..."
    return s


def _find_label(entry: dict, node: Optional[dict]) -> str:
    if node is None:
        return "?"
    if entry.get("type") == "name":
        return str(node.get("kind") or node.get("tag") or "?")
    return _clean_name(node) or str(node.get("kind") or "?")


def _has_jsx_content(doc: dict) -> bool:
    stats = doc.get("stats")
    if isinstance(stats, dict) and isinstance(stats.get("jsxElements"), int):
        return stats["jsxElements"] > 0
    nodes = doc.get("nodes") or {}
    return any(isinstance(n, dict) and n.get("hasJsx") for n in nodes.values())


def _find_no_match_hint(task_label) -> str:
    task = str(task_label or "TASK")
    return (
        "hint: metadata-only indexes names, not visible texts; "
        "fetch candidate node(s) for visible text/nodal title: "
        f"figma-boy fetch-node {task} <id>"
        f" | figma-boy bridge --task {task} --node-id <id> (rebuilds automatically)"
    )


def cmd_find(args) -> int:
    try:
        doc, task_dir = load_document(getattr(args, "task", None), getattr(args, "tmp_root", None))
    except QueryError as exc:
        sys.stderr.write(f"figma-boy find: {exc}\n")
        return 1
    query = str(getattr(args, "query", "") or "")
    use_regex = bool(getattr(args, "regex", False))
    limit = int(getattr(args, "limit", 30))
    if use_regex:
        try:
            pattern = re.compile(query, re.IGNORECASE)
        except re.error as exc:
            sys.stderr.write(f"figma-boy find: invalid regex {query!r}: {exc}\n")
            return 1

        def matches(text: str) -> bool:
            return pattern.search(text) is not None
    else:
        needle = query.casefold()

        def matches(text: str) -> bool:
            return needle in str(text).casefold()

    entries = doc.get("search") or []
    hits = [e for e in entries if isinstance(e, dict) and matches(str(e.get("text", "")))]
    if not hits:
        lines = ["(no matches)"]
        if not _has_jsx_content(doc):
            task_label = getattr(args, "task", None) or task_dir.name
            lines.append(_find_no_match_hint(task_label))
        sys.stdout.write("\n".join(lines) + "\n")
        return 0
    max_show = max(0, limit)
    shown = hits[:max_show]
    nodes = doc.get("nodes") or {}
    out: List[str] = []
    for e in shown:
        nid = str(e.get("id", "?"))
        node = nodes.get(nid)
        typ = str(e.get("type", "?"))
        label = _find_label(e, node).replace("|", "/")
        out.append(f"{nid} | {typ} | {label} | {_snippet(e.get('text', ''))}")
    remaining = len(hits) - len(shown)
    if remaining > 0:
        out.append(f"... ({remaining} more)")
    sys.stdout.write("\n".join(out) + "\n")
    return 0


def _fetch_hint(task_label, node_id: str) -> str:
    task = str(task_label or "TASK")
    nid = str(node_id)
    return (
        f"hint: fetch JSX: figma-boy fetch-node {task} {nid}"
        f" | figma-boy bridge --task {task} --node-id {nid}"
    )


def _meta_only_slice(doc: dict, node: dict, task_label=None) -> str:
    lines = [_outline_header(node, prefix="slice")]
    parts = [
        f"source={node.get('source', 'meta')}",
        f"bytes={human_bytes(node.get('bytes', 0))}",
        f"kids={len(node.get('children') or [])}",
        f"hidden={'true' if node.get('hidden') else 'false'}",
    ]
    meta = node.get("meta") or {}
    coord_parts = []
    for key in ("x", "y", "width", "height"):
        val = meta.get(key)
        if val is not None:
            coord_parts.append(f"{key}={val}")
    meta_str = "(" + ", ".join(coord_parts) + ")" if coord_parts else "none"
    lines.append("meta-only: no JSX; " + " ".join(parts) + f" meta={meta_str}")
    lines.append(_fetch_hint(task_label, str(node.get("id", "?"))))
    child_lines, missing = _child_lines(doc, node)
    if not node.get("children"):
        lines.append("(no children)")
    lines.extend(child_lines)
    if missing:
        lines.append(f"(missing child ids: {', '.join(missing)})")
    return "\n".join(lines) + "\n"


def cmd_slice(args) -> int:
    try:
        doc, task_dir = load_document(getattr(args, "task", None), getattr(args, "tmp_root", None))
    except QueryError as exc:
        sys.stderr.write(f"figma-boy slice: {exc}\n")
        return 1
    requested = getattr(args, "node_id", None)
    node_id = _resolve_node_id(doc, requested)
    if node_id is None:
        sys.stderr.write(f"node not found: {requested}\n")
        sys.stderr.write(
            f"try: figma-boy outline {getattr(args, 'task', '')} <parent?> or "
            f"figma-boy find {getattr(args, 'task', '')} <query>\n"
        )
        return 1
    node = doc["nodes"][node_id]
    if not node.get("hasJsx") or not node.get("span"):
        task_label = getattr(args, "task", None) or task_dir.name
        sys.stdout.write(_meta_only_slice(doc, node, task_label))
        return 0
    try:
        text = render_slice(
            doc,
            task_dir,
            node_id,
            depth=int(getattr(args, "depth", 1)),
            full=bool(getattr(args, "full", False)),
            compact=bool(getattr(args, "compact", False)),
            no_defs=bool(getattr(args, "no_defs", False)),
        )
    except RenderError as exc:
        sys.stderr.write(f"figma-boy slice: {exc}\n")
        return 1
    sys.stdout.write(text)
    return 0


def cmd_text(args) -> int:
    try:
        doc, task_dir = load_document(getattr(args, "task", None), getattr(args, "tmp_root", None))
    except QueryError as exc:
        sys.stderr.write(f"figma-boy text: {exc}\n")
        return 1
    requested = getattr(args, "node_id", None)
    node_id = _resolve_node_id(doc, requested)
    if node_id is None:
        sys.stderr.write(f"figma-boy text: node not found: {requested}\n")
        sys.stderr.write(
            f"try: figma-boy outline {getattr(args, 'task', '')} <parent?> or "
            f"figma-boy find {getattr(args, 'task', '')} <query>\n"
        )
        return 1
    node = doc["nodes"][node_id]
    if not node.get("hasJsx") or not node.get("span"):
        field_text = node.get("text")
        if field_text:
            sys.stdout.write(str(field_text).strip() + "\n")
        else:
            task_label = getattr(args, "task", None) or task_dir.name
            sys.stdout.write(
                f"(meta-only node {node_id}: {node.get('kind') or 'element'} "
                f"{_clean_name(node)}; no JSX text)\n"
                + _fetch_hint(task_label, node_id)
                + "\n"
            )
        return 0
    try:
        lines = iter_visible_texts(doc, task_dir, node_id)
    except RenderError as exc:
        sys.stderr.write(f"figma-boy text: {exc}\n")
        return 1
    if not lines:
        sys.stdout.write("(no text)\n")
        return 0
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def cmd_stats(args) -> int:
    try:
        doc, task_dir = load_document(getattr(args, "task", None), getattr(args, "tmp_root", None))
    except QueryError as exc:
        sys.stderr.write(f"figma-boy stats: {exc}\n")
        return 1
    doc_path = task_dir / paths.DOCUMENT_REL
    try:
        document_bytes = doc_path.stat().st_size
    except OSError:
        document_bytes = 0
    raw_files = doc.get("rawFiles") or {}
    raw_bytes = sum(int(v.get("bytes") or 0) for v in raw_files.values() if isinstance(v, dict))
    nodes = doc.get("nodes") or {}
    by_source: dict = {}
    for n in nodes.values():
        if not isinstance(n, dict):
            continue
        src = str(n.get("source") or "unknown")
        by_source[src] = by_source.get(src, 0) + 1
    classes_count = 0
    classes_path = task_dir / paths.CLASSES_REL
    if classes_path.is_file():
        try:
            cls_obj = json.loads(classes_path.read_text(encoding="utf-8"))
            if isinstance(cls_obj, dict) and isinstance(cls_obj.get("series"), list):
                classes_count = len(cls_obj["series"])
        except Exception:
            classes_count = 0
    out = {
        "task": task_dir.name,
        "taskDir": str(task_dir),
        "rootId": doc.get("rootId"),
        "rawFiles": {"count": len(raw_files), "bytes": raw_bytes},
        "nodes": {"total": len(nodes), "bySource": dict(sorted(by_source.items()))},
        "search": len(doc.get("search") or []),
        "classes": classes_count,
        "documentBytes": document_bytes,
    }
    sys.stdout.write(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n")
    return 0


def _task_root_id(task_dir) -> Optional[str]:
    manifest = task_dir / "task.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("rootNodeId"):
                return str(data["rootNodeId"])
        except Exception:
            pass
    doc_path = task_dir / paths.DOCUMENT_REL
    if doc_path.is_file():
        try:
            doc = json.loads(doc_path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and doc.get("rootId"):
                return str(doc["rootId"])
        except Exception:
            pass
    meta_path = task_dir / paths.METADATA_REL
    if meta_path.is_file():
        try:
            root, _ = meta_xml.parse_metadata(meta_path.read_text(encoding="utf-8", errors="replace"))
            if root.get("id"):
                return str(root["id"])
        except Exception:
            pass
    return None


def cmd_list(args) -> int:
    try:
        tr = paths.tmp_root(getattr(args, "tmp_root", None))
    except Exception as exc:
        sys.stderr.write(f"figma-boy list: {exc}\n")
        return 1
    if not tr.is_dir():
        sys.stdout.write("(no tasks)\n")
        return 0
    task_dirs = []
    try:
        entries = sorted(tr.iterdir(), key=lambda p: p.name)
    except OSError:
        entries = []
    for d in entries:
        if not d.is_dir() or d.name.startswith("."):
            continue
        is_task = (
            (d / "task.json").is_file()
            or (d / "raw").is_dir()
            or (d / "build" / "document.json").is_file()
        )
        if is_task:
            task_dirs.append(d)
    if not task_dirs:
        sys.stdout.write("(no tasks)\n")
        return 0
    lines: List[str] = []
    for d in task_dirs:
        root_id = _task_root_id(d) or "-"
        raw_dir = d / "raw"
        fetched = 0
        raw_bytes = 0
        if raw_dir.is_dir():
            for p in sorted(raw_dir.rglob("*.get_design_context.txt")):
                if p.is_file():
                    fetched += 1
                    try:
                        raw_bytes += p.stat().st_size
                    except OSError:
                        pass
        built = "yes" if (d / "build" / "document.json").is_file() else "no"
        lines.append(f"{d.name} | {root_id} | {fetched} | {human_bytes(raw_bytes)} | {built}")
    sys.stdout.write("\n".join(lines) + "\n")
    return 0

