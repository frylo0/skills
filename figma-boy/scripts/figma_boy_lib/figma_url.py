"""Parse Figma design/make URLs into canonical file key + node id."""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse


class FigmaUrlError(ValueError):
    """Raised when a Figma URL is missing required pieces."""


def normalize_node_id(value: str) -> str:
    """Normalize node-id URL form (34481-253368) to API form (34481:253368)."""
    v = unquote(str(value)).strip()
    if not v:
        return v
    if ":" not in v and re.fullmatch(r"\d+-\d+", v):
        return v.replace("-", ":", 1)
    if ":" not in v and "-" in v and re.fullmatch(r"[A-Za-z0-9_-]+", v):
        return v.replace("-", ":", 1)
    return v


def node_id_param(node_id: str) -> str:
    """API node id to URL query form (34481:253368 -> 34481-253368)."""
    return str(node_id).replace(":", "-")


def canonical_url(
    file_key: str,
    node_id: str,
    kind: str = "design",
    name: Optional[str] = None,
) -> str:
    """Build a canonical Figma URL for a file key and node id."""
    nid = node_id_param(node_id)
    if kind == "make":
        suffix = f"/{name}" if name else ""
        return f"https://www.figma.com/make/{file_key}{suffix}?node-id={nid}"
    suffix = f"/{name}" if name else ""
    return f"https://www.figma.com/design/{file_key}{suffix}?node-id={nid}"


def parse_figma_url(url: str) -> dict:
    """Parse a Figma URL.

    Supports /design/<key>/..., /design/<key>/branch/<branchKey>/..., /make/<key>.
    For branch URLs the branchKey is used as fileKey and originalFileKey is kept.
    Raises FigmaUrlError on missing file key or node id (make defaults node 0:1).
    """
    if not url or not str(url).strip():
        raise FigmaUrlError("empty Figma URL")
    parsed = urlparse(str(url).strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise FigmaUrlError(f"not an absolute Figma URL: {url!r}")
    host = parsed.netloc.lower()
    if "figma.com" not in host:
        raise FigmaUrlError(f"not a figma.com URL: {url!r}")
    parts = [unquote(p) for p in parsed.path.split("/") if p]
    kind = ""
    file_key = ""
    branch_key = None
    name = None
    if len(parts) >= 2 and parts[0] == "design":
        kind = "design"
        file_key = parts[1]
        if len(parts) >= 4 and parts[2] == "branch":
            branch_key = parts[3]
            name = parts[4] if len(parts) > 4 else None
        else:
            name = parts[2] if len(parts) > 2 else None
    elif len(parts) >= 2 and parts[0] == "make":
        kind = "make"
        file_key = parts[1]
        name = parts[2] if len(parts) > 2 else None
    else:
        raise FigmaUrlError(f"unsupported Figma URL path: {parsed.path!r}")

    if not file_key:
        raise FigmaUrlError("missing fileKey in Figma URL")
    effective_key = branch_key or file_key
    qs = parse_qs(parsed.query, keep_blank_values=True)
    raw_node = None
    for key in ("node-id", "nodeId"):
        vals = qs.get(key)
        if vals and vals[0].strip():
            raw_node = vals[0]
            break
    if raw_node:
        node_id = normalize_node_id(raw_node)
    elif kind == "make":
        node_id = "0:1"
    else:
        raise FigmaUrlError("missing node-id in Figma URL")
    if not node_id:
        if kind == "make":
            node_id = "0:1"
        else:
            raise FigmaUrlError("missing node-id in Figma URL")

    out = {
        "url": str(url).strip(),
        "kind": kind,
        "fileKey": effective_key,
        "nodeId": node_id,
        "name": name,
    }
    if branch_key:
        out["branchKey"] = branch_key
        out["originalFileKey"] = file_key
    out["canonical"] = canonical_url(effective_key, node_id, kind=kind, name=name)
    return out


parse_url = parse_figma_url

