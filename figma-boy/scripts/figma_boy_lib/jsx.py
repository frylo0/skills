"""Heuristic JSX parser and definition extractor for Figma get_design_context text."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import meta_xml


@dataclass
class Element:
    tag: str
    open_raw: str
    attrs_raw: str
    self_closing: bool
    start: int
    open_end: int = 0
    close_start: int = 0
    end: int = 0
    children: List["Element"] = field(default_factory=list)
    text_parts: List[str] = field(default_factory=list)
    parent: Optional["Element"] = field(default=None, repr=False, compare=False)
    start_line: int = 0
    end_line: int = 0
    exported: bool = False

    @property
    def open_start(self) -> int:
        return self.start

    @property
    def byte_size(self) -> int:
        return self.end - self.start


def strip_frontmatter(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    if text.startswith("---"):
        m = re.match(r"^---\s*\r?\n.*?\r?\n---\s*(?:\r?\n|$)", text, re.S)
        if m:
            return text[m.end():]
    return text


def _line_offsets(text: str) -> List[int]:
    offs = [0]
    for m in re.finditer("\n", text):
        offs.append(m.end())
    return offs


def _scan_tag(s: str, start: int) -> int:
    """Return index just after the '>' closing a tag starting at '<'."""
    i = start + 1
    quote = None
    brace = 0
    n = len(s)
    while i < n:
        c = s[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        else:
            if c in "\"'":
                quote = c
            elif c == "{":
                brace += 1
            elif c == "}":
                brace = max(0, brace - 1)
            elif c == ">" and brace == 0:
                return i + 1
        i += 1
    raise ValueError(f"unterminated tag near: {s[start:start+80]!r}")


def _split_open(open_raw: str) -> Tuple[str, str, bool, bool]:
    """Return (tag, attrs_raw, self_closing, is_closing)."""
    inner = open_raw[1:-1].strip()
    if inner.startswith("/"):
        return inner[1:].strip(), "", False, True
    self_closing = inner.endswith("/")
    if self_closing:
        inner = inner[:-1].rstrip()
    m = re.match(r"([^\s/>]+)", inner)
    tag = m.group(1) if m else ""
    attrs = inner[m.end():].strip() if m else ""
    return tag, attrs, self_closing, False


def _shift_element(el: Element, offset: int):
    if offset:
        el.start += offset
        el.open_end += offset
        el.close_start += offset
        el.end += offset
    for c in el.children:
        _shift_element(c, offset)


def parse_jsx(code: str, base_offset: int = 0) -> List[Element]:
    """Parse all top-level JSX roots from a code region.

    Offsets are absolute char offsets after adding base_offset.
    Handles quotes/braces in tags, inline text, self-closing tags and fragments.
    """
    lines = code.splitlines(keepends=True)
    line_start = _line_offsets(code)
    roots: List[Element] = []
    stack: List[Element] = []
    export_match = re.search(r"\bexport\s+default\b", code)
    export_pos = export_match.start() if export_match else None

    def mark_exported(el: Element):
        if export_pos is not None and el.start >= export_pos:
            el.exported = True

    def add_child(el: Element):
        if stack:
            el.parent = stack[-1]
            stack[-1].children.append(el)
        else:
            roots.append(el)
        mark_exported(el)

    for idx, raw_line in enumerate(lines):
        line = raw_line.rstrip("\r\n")
        stripped = line.strip()
        if not stripped:
            continue
        base = line_start[idx]
        lead = len(line) - len(line.lstrip())
        line_end = base + len(line)

        if not stack:
            if not stripped.startswith("<"):
                continue
            if stripped.startswith("</"):
                continue
            pos = base + lead
            if stripped.startswith("<>"):
                el = Element(tag="#fragment", open_raw="<>", attrs_raw="",
                             self_closing=False, start=pos, start_line=idx)
                el.open_end = el.close_start = pos + 2
                el.end = pos + 2
                stack.append(el)
                continue
            try:
                end = _scan_tag(code, pos)
            except ValueError:
                continue
            open_raw = code[pos:end]
            tag, attrs, self_close, closing = _split_open(open_raw)
            if closing:
                continue
            el = Element(tag=tag, open_raw=open_raw, attrs_raw=attrs,
                         self_closing=self_close, start=pos, start_line=idx)
            el.open_end = end
            el.close_start = end
            el.end = end
            rest = code[end:line_end].strip()
            if self_close:
                el.end_line = idx
                mark_exported(el)
                roots.append(el)
            else:
                close = f"</{tag}>"
                if rest.endswith(close):
                    inner = rest[:-len(close)]
                    if inner:
                        el.text_parts.append(inner)
                    close_start = code.rfind(close, end, line_end)
                    el.close_start = close_start
                    el.end = close_start + len(close)
                    el.end_line = idx
                    mark_exported(el)
                    roots.append(el)
                else:
                    if rest:
                        el.text_parts.append(rest)
                    stack.append(el)
            continue

        cur = stack[-1]
        if stripped == "<>":
            pos = base + lead
            el = Element(tag="#fragment", open_raw="<>", attrs_raw="",
                         self_closing=False, start=pos, start_line=idx)
            el.open_end = el.close_start = pos + 2
            el.end = pos + 2
            el.parent = cur
            cur.children.append(el)
            mark_exported(el)
            stack.append(el)
            continue
        if stripped == "</>":
            pos = base + lead
            el = stack.pop()
            el.close_start = pos
            el.end = pos + 3
            el.end_line = idx
            if not stack:
                if el not in roots:
                    roots.append(el)
                    mark_exported(el)
            continue
        if stripped.startswith("</"):
            pos = base + lead
            try:
                end = _scan_tag(code, pos)
            except ValueError:
                continue
            open_raw = code[pos:end]
            tag, _, _, closing = _split_open(open_raw)
            if not closing:
                raise ValueError(f"bad closing tag: {open_raw}")
            j = len(stack) - 1
            while j >= 0 and stack[j].tag != tag:
                j -= 1
            if j < 0:
                # Tolerate stray closing tags in malformed input.
                continue
            while len(stack) > j:
                el = stack.pop()
                el.close_start = pos
                el.end = end
                el.end_line = idx
                if not stack:
                    if el not in roots:
                        roots.append(el)
                        mark_exported(el)
            continue
        if stripped.startswith("<"):
            pos = base + lead
            try:
                end = _scan_tag(code, pos)
            except ValueError:
                cur.text_parts.append(stripped)
                continue
            open_raw = code[pos:end]
            tag, attrs, self_close, closing = _split_open(open_raw)
            if closing or not tag:
                continue
            el = Element(tag=tag, open_raw=open_raw, attrs_raw=attrs,
                         self_closing=self_close, start=pos, start_line=idx)
            el.open_end = end
            el.close_start = end
            el.end = end
            rest = code[end:line_end].strip()
            if self_close:
                el.end_line = idx
                el.parent = cur
                cur.children.append(el)
                mark_exported(el)
                if rest:
                    cur.text_parts.append(rest)
                continue
            close = f"</{tag}>"
            if rest.endswith(close):
                inner = rest[:-len(close)]
                if inner:
                    el.text_parts.append(inner)
                close_start = code.rfind(close, end, line_end)
                el.close_start = close_start
                el.end = close_start + len(close)
                el.end_line = idx
                el.parent = cur
                cur.children.append(el)
                mark_exported(el)
            else:
                if rest:
                    el.text_parts.append(rest)
                el.parent = cur
                cur.children.append(el)
                mark_exported(el)
                stack.append(el)
            continue
        cur.text_parts.append(stripped)

    while stack:
        el = stack.pop()
        el.close_start = len(code)
        el.end = len(code)
        el.end_line = max(0, len(lines) - 1)
        if el.parent is None and el not in roots:
            roots.append(el)
            mark_exported(el)

    if base_offset:
        for r in roots:
            _shift_element(r, base_offset)
    return roots


parse_jsx_roots = parse_jsx


def iter_elements(roots: List[Element]):
    for r in roots:
        stack = [r]
        while stack:
            el = stack.pop()
            yield el
            stack.extend(reversed(el.children))


_ATTR_CACHE: Dict[str, re.Pattern] = {}


def attr_value(open_raw: str, name: str) -> Optional[str]:
    """Return a static JSX attribute string value (without quotes), or None."""
    pat = _ATTR_CACHE.get(name)
    if pat is None:
        pat = re.compile(
            r"(?<![\w:.-])" + re.escape(name) + r"\s*=\s*(?:\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)')"
        )
        _ATTR_CACHE[name] = pat
    m = pat.search(open_raw)
    if not m:
        return None
    raw = m.group(1) if m.group(1) is not None else m.group(2)
    return raw.replace('\\"', '"').replace("\\'", "'")


def data_node_id(el: Element) -> Optional[str]:
    return attr_value(el.open_raw, "data-node-id")


def data_name(el: Element) -> Optional[str]:
    return attr_value(el.open_raw, "data-name")


def find_export_root(roots: List[Element], expected_id: Optional[str] = None) -> Element:
    """Choose the exported JSX root, skipping helper function roots."""
    if not roots:
        raise ValueError("no JSX root found")
    if expected_id:
        for r in roots:
            if data_node_id(r) == expected_id:
                r.exported = True
                return r
        for r in roots:
            for el in iter_elements([r]):
                if data_node_id(el) == expected_id:
                    return el
    exported = [r for r in roots if r.exported]
    if exported:
        return exported[0]
    if len(roots) == 1:
        return roots[0]
    # Fallback: last root is typically the exported component after helpers.
    return roots[-1]


def split_code_and_tail(raw: str) -> Tuple[str, str]:
    """Split code region from advisory prose footer at a line-start marker."""
    m = re.search(
        r"(?m)^(?:SUPER CRITICAL:|Node ids have been added|The generated code contains)",
        raw,
    )
    if not m:
        return raw, ""
    return raw[: m.start()], raw[m.start():]


def _skip_string(text: str, i: int) -> int:
    q = text[i]
    n = len(text)
    i += 1
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if q == '"' and c == "$" and i + 1 < n and text[i + 1] == "{":
            i = _scan_balanced(text, i + 1, "{", "}")
            continue
        if c == q:
            return i + 1
        i += 1
    return n


def _scan_balanced(text: str, start: int, open_ch: str, close_ch: str) -> int:
    """Return index just after matching close_ch for open_ch at start."""
    n = len(text)
    i = start + 1
    depth = 1
    while i < n:
        c = text[i]
        if c in "\"'":
            i = _skip_string(text, i)
            continue
        if c == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                nl = text.find("\n", i + 2)
                i = n if nl < 0 else nl + 1
                continue
            if nxt == "*":
                end = text.find("*/", i + 2)
                i = n if end < 0 else end + 2
                continue
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


_PREFIX_RE = re.compile(
    r"(?m)^[ \t]*(const\s+assetPathPrefix\s*=\s*(?:\"[^\"]*\"|'[^']*')\s*;?)[ \t]*$"
)
_ASSET_RE = re.compile(
    r"(?m)^[ \t]*(const\s+(img[A-Za-z0-9_]*)\s*=\s*[^;\n]*;?)[ \t]*$"
)
_FUNC_RE = re.compile(
    r"(?m)^[ \t]*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\("
)


def _find_type_block(code: str, func_line_start: int, func_name: str) -> Optional[Tuple[int, int]]:
    prefix = code[:func_line_start]
    pat = re.compile(
        r"(?m)^[ \t]*(?:export\s+)?(?:type|interface)\s+"
        + re.escape(func_name)
        + r"(?:Props)?\s*(?:=|\{)"
    )
    matches = list(pat.finditer(prefix))
    if not matches:
        return None
    m = matches[-1]
    start = m.start()
    brace = code.find("{", m.start(), func_line_start)
    if brace < 0:
        # Simple type alias without braces: take through ';'.
        semi = code.find(";", m.end(), func_line_start)
        end = func_line_start if semi < 0 else semi + 1
        return start, end
    end = _scan_balanced(code, brace, "{", "}")
    return start, end


def extract_defs(code: str) -> dict:
    """Extract assetPrefix, img asset const lines and helper blocks from code."""
    asset_prefix = ""
    m = _PREFIX_RE.search(code)
    if m:
        asset_prefix = m.group(1).strip()

    assets: Dict[str, str] = {}
    for am in _ASSET_RE.finditer(code):
        line = am.group(1).strip()
        var = am.group(2)
        assets[var] = line

    export_match = re.search(r"\bexport\s+default\b", code)
    helpers_code = code[: export_match.start()] if export_match else code
    helpers: Dict[str, str] = {}
    for fn in _FUNC_RE.finditer(helpers_code):
        name = fn.group(1)
        paren_open = fn.end() - 1
        paren_end = _scan_balanced(helpers_code, paren_open, "(", ")")
        brace_open = helpers_code.find("{", paren_end)
        if brace_open < 0:
            continue
        brace_end = _scan_balanced(helpers_code, brace_open, "{", "}")
        line_start = helpers_code.rfind("\n", 0, fn.start()) + 1
        block_start = line_start
        type_block = _find_type_block(helpers_code, line_start, name)
        if type_block is not None:
            block_start = min(block_start, type_block[0])
        block = helpers_code[block_start:brace_end].strip()
        if block:
            helpers[name] = block
    return {"assetPrefix": asset_prefix, "assets": assets, "helpers": helpers}


_TEMPLATE_TEXT_RE = re.compile(r"^\{?\s*`([\s\S]*)`\s*\}?$")
_STRING_TEXT_RE = re.compile(r"^\{?\s*(?:\"((?:\\.|[^\"\\])*)\"|'((?:\\.|[^'\\])*)')\s*\}?$")


def is_structural_text(t: str) -> bool:
    s = t.strip()
    if not s:
        return True
    if s in ("{", "}", "};", "}}", "(", ")"):
        return True
    if s.startswith("{"):
        if _TEMPLATE_TEXT_RE.match(s) or _STRING_TEXT_RE.match(s):
            return False
        return True
    if s.startswith("//") or s.startswith("/*"):
        return True
    return False


def clean_text(t: str) -> str:
    """Return visible text from a raw direct text part, or '' if structural."""
    s = t.strip()
    if not s:
        return ""
    m = _TEMPLATE_TEXT_RE.match(s)
    if m:
        s = m.group(1)
    else:
        m = _STRING_TEXT_RE.match(s)
        if m:
            s = m.group(1) if m.group(1) is not None else m.group(2)
            s = s.replace('\\"', '"').replace("\\'", "'")
        elif s.startswith("{"):
            return ""
    if s.startswith("//") or s.startswith("/*"):
        return ""
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def visible_text_parts(el: Element) -> List[str]:
    out = []
    for t in el.text_parts:
        cleaned = clean_text(t)
        if cleaned:
            out.append(cleaned)
    return out


def is_sparse_response(text: str) -> bool:
    """Detect sparse XML metadata responses (as opposed to JSX code responses)."""
    if not text:
        return False
    body = strip_frontmatter(text).strip()
    if not body:
        return False
    if re.search(r"\bexport\s+default\s+", body) or re.search(r"\breturn\s*\(\s*<", body):
        return False
    low = body.lower()
    if "sparse metadata response" in low or "too large to fit into context" in low:
        return True
    if body.startswith("<") and not body.startswith("<>"):
        try:
            meta_xml.parse_metadata(body)
            return True
        except Exception:
            return False
    return False


def parse_metadata_from_text(text: str) -> Tuple[dict, dict]:
    """Parse metadata XML text; raises if not a metadata tree."""
    if not is_sparse_response(text):
        raise ValueError("text is not a sparse metadata response")
    return meta_xml.parse_metadata(text)

