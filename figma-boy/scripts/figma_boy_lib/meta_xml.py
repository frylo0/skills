"""Parse Figma sparse metadata XML responses into a tree and id map."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import List, Optional, Tuple


class MetadataParseError(ValueError):
    """Raised when metadata XML cannot be parsed."""


def strip_frontmatter(text: str) -> str:
    """Remove a leading YAML-ish frontmatter block when present."""
    if text.startswith("\ufeff"):
        text = text[1:]
    if text.startswith("---"):
        m = re.match(r"^---\s*\r?\n.*?\r?\n---\s*(?:\r?\n|$)", text, re.S)
        if m:
            return text[m.end():]
    return text


def _parse_tag_end(text: str, start: int) -> int:
    """Find index just after '>' for a tag starting at '<', respecting quotes."""
    i = start + 1
    quote = None
    n = len(text)
    while i < n:
        c = text[i]
        if quote:
            if c == quote:
                quote = None
        else:
            if c in "\"'":
                quote = c
            elif c == ">":
                return i + 1
        i += 1
    raise MetadataParseError(f"unterminated XML tag near offset {start}")


_TAG_NAME_RE = re.compile(r"<\s*(/?)\s*([A-Za-z_][A-Za-z0-9_.:-]*)")


def extract_xml_root(text: str) -> str:
    """Extract one XML root element, dropping surrounding prose/frontmatter."""
    body = strip_frontmatter(text).strip()
    if not body:
        raise MetadataParseError("empty metadata text")
    m = re.search(r"<([A-Za-z_][A-Za-z0-9_.:-]*)(?=[\s/>])", body)
    if not m:
        raise MetadataParseError("no XML root tag found")
    start = m.start()
    depth = 0
    i = start
    n = len(body)
    while i < n:
        lt = body.find("<", i)
        if lt < 0:
            break
        if body.startswith("<!--", lt):
            end = body.find("-->", lt + 4)
            if end < 0:
                raise MetadataParseError("unterminated XML comment")
            i = end + 3
            continue
        if body.startswith("<![CDATA[", lt):
            end = body.find("]]>", lt + 9)
            if end < 0:
                raise MetadataParseError("unterminated CDATA")
            i = end + 3
            continue
        if body.startswith("<?", lt):
            end = body.find("?>", lt + 2)
            if end < 0:
                raise MetadataParseError("unterminated XML processing instruction")
            i = end + 2
            continue
        end = _parse_tag_end(body, lt)
        raw = body[lt:end]
        tn = _TAG_NAME_RE.match(raw)
        if not tn:
            i = end
            continue
        closing = bool(tn.group(1))
        self_closing = raw.rstrip().endswith("/>")
        if closing:
            depth -= 1
            if depth == 0:
                return body[start:end]
            if depth < 0:
                raise MetadataParseError("unbalanced XML closing tag")
        elif not self_closing:
            depth += 1
        else:
            if depth == 0:
                return raw
        i = end
    raise MetadataParseError("unterminated XML root element")


def _num(value):
    if value is None:
        return None
    s = str(value).strip()
    if s == "":
        return None
    try:
        f = float(s)
        if f.is_integer():
            return int(f)
        return f
    except ValueError:
        return value


def _bool(value) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


def _node_from_et(elem, parent_id=None) -> Tuple[dict, dict]:
    attrs = dict(elem.attrib)
    node_id = attrs.get("id")
    tag = "Instance" if elem.tag == "instance" else elem.tag
    node = {
        "id": node_id,
        "name": attrs.get("name", ""),
        "kind": tag,
        "attrs": attrs,
        "x": _num(attrs.get("x")),
        "y": _num(attrs.get("y")),
        "width": _num(attrs.get("width")),
        "height": _num(attrs.get("height")),
        "hidden": _bool(attrs.get("hidden", "false")),
        "parent": parent_id,
        "children": [],
    }
    return node


def parse_metadata(text: str) -> Tuple[dict, dict]:
    """Parse metadata XML text into (root_node, {id: node}).

    Each node has id/name/kind/attrs/x/y/width/height/hidden/parent/children.
    children is a list of child node dicts.
    """
    xml = extract_xml_root(text)
    try:
        root_el = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise MetadataParseError(f"Invalid metadata XML: {exc}") from exc

    nodes = {}

    def convert(elem, parent_id=None):
        node = _node_from_et(elem, parent_id)
        nid = node.get("id")
        # Assign a stable synthetic id for malformed nodes missing id.
        if not nid:
            nid = f"~meta#{len(nodes)}"
            node["id"] = nid
        node["parent"] = parent_id
        # Keep the first occurrence of duplicate ids; still recurse children.
        if nid not in nodes:
            nodes[nid] = node
        for child in list(elem):
            child_node = convert(child, nid)
            node["children"].append(child_node)
        return node

    root = convert(root_el, None)
    return root, nodes


parse_metadata_xml = parse_metadata
parse_meta_xml = parse_metadata

