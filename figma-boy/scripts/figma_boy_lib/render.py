"""JSX slice rendering, visible-text extraction and def collection for figma-boy."""
from __future__ import annotations

import re
import textwrap
from typing import Dict, Iterable, List, Optional, Tuple

from . import jsx, paths


class RenderError(RuntimeError):
    """Raised when a node's raw JSX span cannot be rendered."""


def human_bytes(n) -> str:
    """Human readable byte size: 0B, 999B, 1.2KB, 3.4MB."""
    try:
        value = int(n or 0)
    except (TypeError, ValueError):
        value = 0
    if value < 0:
        value = 0
    if value < 1024:
        return f"{value}B"
    units = ("KB", "MB", "GB", "TB")
    v = float(value) / 1024.0
    idx = 0
    while v >= 1024.0 and idx < len(units) - 1:
        v /= 1024.0
        idx += 1
    return f"{v:.1f}{units[idx]}"


def _quote_name(name: str) -> str:
    s = str(name or "").replace("|", "\\|").replace('"', '\\"')
    s = re.sub(r"\s+", " ", s).strip()
    return s


def ref_comment(node: dict) -> str:
    """Exact figma-boy ref comment for a collapsed JSX child."""
    nid = str(node.get("id", ""))
    name = _quote_name(node.get("name", ""))
    tag = node.get("tag") or "?"
    kids = node.get("childCount")
    if kids is None:
        kids = len(node.get("children") or [])
    b = human_bytes(node.get("bytes", 0))
    return f'{{/* figma-boy-ref {nid} "{name}" {tag} kids={kids} bytes={b} — figma-boy slice {nid} */}}'


def dedent_lines(text: str) -> List[str]:
    """Dedent a raw span so its first line starts at column 0.

    The first line of a span starts at the '<' character (column 0 relative to
    the span), while continuation lines keep their file indentation. Strip the
    common continuation indent from lines after the first.
    """
    if text is None:
        return []
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    base: Optional[int] = None
    for line in lines[1:]:
        if line.strip():
            ind = len(line) - len(line.lstrip(" \t"))
            base = ind if base is None else min(base, ind)
    if base is None:
        base = 0
    out: List[str] = []
    for idx, line in enumerate(lines):
        if idx == 0:
            out.append(line.rstrip())
            continue
        if not line.strip():
            out.append("")
            continue
        remove = 0
        while remove < len(line) and remove < base and line[remove] in " \t":
            remove += 1
        out.append(line[remove:].rstrip())
    while out and out[0] == "":
        out.pop(0)
    while out and out[-1] == "":
        out.pop()
    return out


def _read_raw(task_dir, rel: str, cache: Dict[str, str]) -> str:
    if not rel:
        raise RenderError("node has no raw source file")
    if rel in cache:
        return cache[rel]
    p = paths.resolve_under(task_dir, rel)
    if not p.is_file():
        raise RenderError(f"raw file not found: {rel}")
    text = p.read_text(encoding="utf-8", errors="replace")
    cache[rel] = text
    return text


def _node_span(node: dict) -> Optional[dict]:
    sp = node.get("span")
    if not isinstance(sp, dict) or not sp.get("file"):
        return None
    return sp


def _inline_children(doc: dict, node: dict) -> List[dict]:
    """JSX children physically embedded in this node's raw span, in DOM order."""
    nodes = doc.get("nodes", {})
    sp = _node_span(node)
    if sp is None:
        return []
    out = []
    for cid in node.get("children") or []:
        child = nodes.get(cid)
        if not child or not child.get("hasJsx"):
            continue
        csp = _node_span(child)
        if csp is None or csp.get("file") != sp.get("file"):
            continue
        # Only children whose span sits inside this node's content.
        start = csp.get("start", 0)
        end = csp.get("end", 0)
        if start < sp.get("openEnd", 0) or end > sp.get("closeStart", sp.get("end", 0)):
            continue
        out.append(child)
    out.sort(key=lambda c: (c["span"].get("start", 0), c["span"].get("end", 0)))
    return out


def _open_tag_fragment(raw: str, sp: dict) -> str:
    """Raw opening tag, with continuation lines dedented relative to start col."""
    start = sp.get("start", 0)
    open_end = sp.get("openEnd", start)
    frag = raw[start:open_end]
    if "\n" not in frag:
        return frag
    frag = frag.replace("\r\n", "\n").replace("\r", "\n")
    line_start = raw.rfind("\n", 0, start) + 1
    col = start - line_start
    parts = frag.split("\n")
    out = [parts[0].rstrip()]
    for line in parts[1:]:
        remove = 0
        while remove < len(line) and remove < col and line[remove] in " \t":
            remove += 1
        out.append(line[remove:].rstrip())
    return "\n".join(out)


def _prefix_lines(fragment: str, indent: str) -> List[str]:
    lines = fragment.split("\n")
    return [(indent + ln) if ln.strip() else "" for ln in lines]


def _append_gap(lines: List[str], gap: str, indent: str):
    if not gap:
        return
    gap = gap.replace("\r\n", "\n").replace("\r", "\n")
    for line in gap.split("\n"):
        s = line.strip()
        if s:
            lines.append(indent + s)


def _render_node_lines(
    doc: dict,
    task_dir,
    node: dict,
    depth_left: int,
    full: bool,
    indent: str,
    raw_cache: Dict[str, str],
) -> List[str]:
    sp = _node_span(node)
    if sp is None:
        return [indent + f"(no JSX span for {node.get('id', '?')})"]
    raw = _read_raw(task_dir, sp["file"], raw_cache)
    start = sp.get("start", 0)
    end = sp.get("end", len(raw))
    kids = _inline_children(doc, node)
    if full or not kids:
        span_text = raw[start:end]
        return _prefix_lines("\n".join(dedent_lines(span_text)), indent)

    open_raw = _open_tag_fragment(raw, sp)
    lines: List[str] = _prefix_lines(open_raw, indent)
    child_indent = indent + "  "
    pos = sp.get("openEnd", start)
    close_start = sp.get("closeStart", end)
    for child in kids:
        csp = child["span"]
        _append_gap(lines, raw[pos:csp.get("start", pos)], child_indent)
        if depth_left > 0:
            lines.extend(
                _render_node_lines(doc, task_dir, child, depth_left - 1, False, child_indent, raw_cache)
            )
        else:
            lines.append(child_indent + ref_comment(child))
        pos = csp.get("end", pos)
    _append_gap(lines, raw[pos:close_start], child_indent)
    if not sp.get("selfClosing"):
        close_raw = raw[close_start:end]
        if close_raw:
            lines.extend(_prefix_lines(close_raw, indent))
    return lines


def _compact_markup(lines: Iterable[str]) -> str:
    parts: List[str] = []
    out = ""
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if not out:
            out = s
            continue
        if (
            out.endswith(">")
            or out.endswith("}")
            or s.startswith("<")
            or s.startswith("{")
            or s.startswith("}")
        ):
            out += s
        else:
            out += " " + s
    return out


def _defs_for_rendered(
    doc: dict,
    raw_file_rel: Optional[str],
    rendered_text: str,
) -> List[str]:
    if not raw_file_rel:
        return []
    rf = (doc.get("rawFiles") or {}).get(raw_file_rel) or {}
    assets: Dict[str, str] = rf.get("assets") or {}
    helpers: Dict[str, str] = rf.get("helpers") or {}
    asset_prefix = rf.get("assetPrefix") or ""

    # Ignore generated ref comments when scanning for references.
    scan = re.sub(r"\{/\*.*?\*/\}", "", rendered_text or "", flags=re.S)

    used_assets: List[str] = []
    for m in re.finditer(r"\b(img[A-Za-z0-9_]*)\b", scan):
        var = m.group(1)
        if var in assets and var not in used_assets:
            used_assets.append(var)

    used_helpers: List[str] = []
    for m in re.finditer(r"<\s*/?\s*([A-Za-z_$][\w$]*)", scan):
        name = m.group(1)
        if name in helpers and name not in used_helpers:
            used_helpers.append(name)

    out: List[str] = []
    needs_prefix = bool(used_assets) or bool(re.search(r"\bassetPathPrefix\b", scan))
    if needs_prefix and asset_prefix:
        out.append(asset_prefix.strip())
    for var in used_assets:
        line = assets.get(var)
        if line:
            out.append(line.strip())
    for name in used_helpers:
        block = helpers.get(name) or ""
        block = textwrap.dedent(block).strip()
        if block:
            out.append(block)
    return out


def render_slice(
    doc: dict,
    task_dir,
    node_id: str,
    depth: int = 1,
    full: bool = False,
    compact: bool = False,
    no_defs: bool = False,
    raw_cache: Optional[Dict[str, str]] = None,
) -> str:
    """Render the JSX slice for node_id according to the figma-boy slice contract."""
    nodes = doc.get("nodes", {})
    node = nodes.get(node_id)
    if node is None:
        raise RenderError(f"node not found: {node_id}")
    sp = _node_span(node)
    if not node.get("hasJsx") or sp is None:
        raise RenderError(f"node has no JSX: {node_id}")
    cache = raw_cache if raw_cache is not None else {}
    depth_left = max(0, int(depth))
    lines = _render_node_lines(doc, task_dir, node, depth_left, bool(full), "", cache)
    markup = "\n".join(lines)
    defs: List[str] = []
    if not no_defs:
        defs = _defs_for_rendered(doc, sp.get("file"), markup)

    if compact:
        if defs:
            defs_text = "\n".join(defs)
            return defs_text + "\n\n" + _compact_markup(lines) + "\n"
        return _compact_markup(lines) + "\n"

    chunks: List[str] = []
    if defs:
        chunks.append("\n".join(defs))
        chunks.append("\n".join(lines))
    return "\n\n".join(chunks) + "\n"


def _gap_texts(gap: str) -> List[str]:
    out: List[str] = []
    if not gap:
        return out
    gap = gap.replace("\r\n", "\n").replace("\r", "\n")
    for line in gap.split("\n"):
        s = line.strip()
        if not s:
            continue
        cleaned = jsx.clean_text(s)
        if cleaned:
            out.append(cleaned)
    return out


def iter_visible_texts(
    doc: dict,
    task_dir,
    node_id: str,
    raw_cache: Optional[Dict[str, str]] = None,
) -> List[str]:
    """Collect visible text lines under node_id in DOM order.

    Direct text gaps are cleaned with jsx.clean_text (skipping structural
    expression-only braces) and adjacent duplicate lines are collapsed.
    """
    nodes = doc.get("nodes", {})
    cache = raw_cache if raw_cache is not None else {}
    texts: List[str] = []

    def emit(value: str):
        value = value.strip()
        if not value:
            return
        if texts and texts[-1] == value:
            return
        texts.append(value)

    def walk(node: dict):
        if not node.get("hasJsx"):
            t = node.get("text")
            if t:
                for line in str(t).splitlines():
                    emit(line)
            return
        sp = _node_span(node)
        if sp is None:
            return
        raw = _read_raw(task_dir, sp["file"], cache)
        if sp.get("selfClosing"):
            return
        kids = _inline_children(doc, node)
        pos = sp.get("openEnd", sp.get("start", 0))
        close_start = sp.get("closeStart", sp.get("end", len(raw)))
        for child in kids:
            csp = child["span"]
            for t in _gap_texts(raw[pos:csp.get("start", pos)]):
                emit(t)
            walk(child)
            pos = csp.get("end", pos)
        for t in _gap_texts(raw[pos:close_start]):
            emit(t)

    node = nodes.get(node_id)
    if node is None:
        raise RenderError(f"node not found: {node_id}")
    walk(node)
    return texts
