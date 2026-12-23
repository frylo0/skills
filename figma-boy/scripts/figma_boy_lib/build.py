"""Build build/document.json + build/classes.json from a task raw/ folder."""
from __future__ import annotations

import collections
import copy
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import jsx, meta_xml, paths


class BuildError(RuntimeError):
    pass


def _norm_rel(value: str) -> str:
    s = str(value).replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _atomic_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".figma-boy-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _guess_node_id_from_rel(rel: str) -> Optional[str]:
    name = Path(rel).name
    for suffix in (".get_design_context.txt", ".get_metadata.txt", ".txt"):
        if name.endswith(suffix):
            stem = name[: -len(suffix)]
            break
    else:
        stem = name
    m = re.fullmatch(r"([A-Za-z]*)(\d+(?:-\d+)+)", stem)
    if not m:
        return None
    prefix = m.group(1)
    nums = m.group(2).split("-")
    if not prefix:
        if len(nums) == 2:
            return f"{nums[0]}:{nums[1]}"
        return None
    if len(nums) < 2:
        return None
    parts = [f"{prefix}{nums[0]}:{nums[1]}"]
    rest = nums[2:]
    for i in range(0, len(rest) - 1, 2):
        parts.append(f"{rest[i]}:{rest[i + 1]}")
    if len(rest) % 2:
        parts.append(rest[-1])
    return ";".join(parts)


def _load_manifest(task_dir: Path) -> Optional[dict]:
    p = task_dir / "task.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


_CLASS_RE_DOUBLE = re.compile(r'className\s*=\s*"((?:[^"\\]|\\.)*)"')
_CLASS_RE_SINGLE = re.compile(r"className\s*=\s*'((?:[^'\\]|\\.)*)'")


def _span_for(rel: str, el: jsx.Element) -> dict:
    return {
        "file": rel,
        "start": el.start,
        "openEnd": el.open_end,
        "closeStart": el.close_start,
        "end": el.end,
        "selfClosing": el.self_closing,
    }


def _span_bytes(raw_text: str, el: jsx.Element) -> int:
    s = max(0, min(len(raw_text), el.start))
    e = max(s, min(len(raw_text), el.end))
    return len(raw_text[s:e].encode("utf-8"))


def build_task(task_dir, force: bool = False) -> dict:
    """Build document.json and classes.json for task_dir; return summary dict."""
    task_dir = Path(task_dir).expanduser().resolve()
    raw_dir = task_dir / "raw"
    if not task_dir.is_dir():
        raise BuildError(f"task directory not found: {task_dir}")
    if not raw_dir.is_dir():
        raise BuildError(f"raw directory not found: {raw_dir}")

    manifest = _load_manifest(task_dir)
    file_to_node: Dict[str, str] = {}
    if manifest:
        nodes_meta = manifest.get("nodes")
        if isinstance(nodes_meta, dict):
            for nid, entry in nodes_meta.items():
                if isinstance(entry, dict):
                    f = entry.get("file")
                    if f:
                        file_to_node[_norm_rel(f)] = str(nid)

    # ---- metadata tree ingestion --------------------------------------------
    meta_root_obj: Optional[dict] = None
    meta_root_id: Optional[str] = None
    meta_nodes: Dict[str, dict] = {}

    def meta_obj_to_internal(node_obj: dict, parent_id: Optional[str]) -> str:
        nid = node_obj.get("id") or f"~meta#{len(meta_nodes)}"
        if nid not in meta_nodes:
            meta_nodes[nid] = {
                "id": nid,
                "name": node_obj.get("name") or "",
                "kind": node_obj.get("kind") or "element",
                "attrs": dict(node_obj.get("attrs") or {}),
                "meta": {
                    "x": node_obj.get("x"),
                    "y": node_obj.get("y"),
                    "width": node_obj.get("width"),
                    "height": node_obj.get("height"),
                },
                "hidden": bool(node_obj.get("hidden", False)),
                "parent": parent_id,
                "children": [],
            }
        elif meta_nodes[nid]["parent"] is None and parent_id is not None:
            meta_nodes[nid]["parent"] = parent_id
        for child in node_obj.get("children") or []:
            cid = meta_obj_to_internal(child, nid)
            if cid not in meta_nodes[nid]["children"]:
                meta_nodes[nid]["children"].append(cid)
        return nid

    def merge_meta_tree(node_obj: dict, parent_id: Optional[str]) -> str:
        nid = node_obj.get("id") or f"~meta#{len(meta_nodes)}"
        if nid in meta_nodes:
            for child in node_obj.get("children") or []:
                cid = merge_meta_tree(child, nid)
                if cid not in meta_nodes[nid]["children"]:
                    meta_nodes[nid]["children"].append(cid)
            return nid
        return meta_obj_to_internal(node_obj, parent_id)

    def ingest_metadata_tree(root_obj: dict):
        nonlocal meta_root_obj, meta_root_id
        if meta_root_id is None:
            meta_root_obj = root_obj
            meta_root_id = meta_obj_to_internal(root_obj, None)
        else:
            rid = root_obj.get("id")
            if rid and rid == meta_root_id:
                merge_meta_tree(root_obj, None)
            elif rid and rid in meta_nodes:
                merge_meta_tree(root_obj, meta_nodes[rid]["parent"])
            else:
                cid = merge_meta_tree(root_obj, meta_root_id)
                if cid != meta_root_id and cid not in meta_nodes[meta_root_id]["children"]:
                    meta_nodes[meta_root_id]["children"].append(cid)

    raw_files_paths = sorted(p for p in raw_dir.rglob("*") if p.is_file())

    metadata_rel_seen = set()
    for p in raw_files_paths:
        rel = p.relative_to(task_dir).as_posix()
        name = p.name
        is_metadata_name = (
            rel == paths.METADATA_REL
            or name.endswith(".get_metadata.txt")
            or name.endswith(".get_metadata.xml")
            or (name.endswith(".xml") and not name.endswith(".get_design_context.txt"))
        )
        if not is_metadata_name:
            continue
        metadata_rel_seen.add(rel)
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            root_obj, _ = meta_xml.parse_metadata(text)
            ingest_metadata_tree(root_obj)
        except Exception as exc:
            if rel == paths.METADATA_REL or name.endswith(".get_metadata.txt"):
                raise BuildError(f"failed to parse {rel}: {exc}") from exc

    # ---- raw responses -----------------------------------------------------
    raw_files_out: Dict[str, dict] = {}
    fetched_raw_bytes: Dict[str, int] = {}
    jsx_responses: List[dict] = []
    sparse_root_ids = set()
    class_counter: collections.Counter = collections.Counter()
    raw_bytes_total = 0
    inferred_nodes: Dict[str, dict] = {}

    for p in raw_files_paths:
        rel = p.relative_to(task_dir).as_posix()
        if rel in metadata_rel_seen:
            continue
        if not p.name.endswith(".get_design_context.txt"):
            continue
        raw_bytes = p.read_bytes()
        file_size = len(raw_bytes)
        raw_text = raw_bytes.decode("utf-8", errors="replace")
        raw_bytes_total += file_size
        manifest_nid = file_to_node.get(_norm_rel(rel))

        if jsx.is_sparse_response(raw_text):
            try:
                root_obj, _ = meta_xml.parse_metadata(raw_text)
            except Exception as exc:
                raise BuildError(f"failed to parse sparse response {rel}: {exc}") from exc
            ingest_metadata_tree(root_obj)
            nid = manifest_nid or root_obj.get("id") or _guess_node_id_from_rel(rel)
            if not nid:
                nid = f"~sparse#{len(raw_files_out)}"
            raw_files_out[rel] = {
                "nodeId": nid,
                "bytes": file_size,
                "codeStart": 0,
                "codeEnd": 0,
                "assetPrefix": "",
                "assets": {},
                "helpers": {},
                "sparse": True,
            }
            fetched_raw_bytes[nid] = file_size
            sparse_root_ids.add(nid)
            inferred_nodes[nid] = {
                "tool": "get_design_context",
                "file": rel,
                "bytes": file_size,
                "kind": "sparse",
            }
            continue

        code, _tail = jsx.split_code_and_tail(raw_text)
        defs = jsx.extract_defs(code)
        try:
            roots = jsx.parse_jsx(code, base_offset=0)
            root = jsx.find_export_root(roots, expected_id=manifest_nid)
        except Exception as exc:
            raise BuildError(f"failed to parse JSX {rel}: {exc}") from exc
        nid = jsx.data_node_id(root) or manifest_nid or _guess_node_id_from_rel(rel)
        if not nid:
            nid = f"~root#{len(jsx_responses)}"
        raw_files_out[rel] = {
            "nodeId": nid,
            "bytes": file_size,
            "codeStart": 0,
            "codeEnd": len(code),
            "assetPrefix": defs["assetPrefix"],
            "assets": defs["assets"],
            "helpers": defs["helpers"],
        }
        fetched_raw_bytes[nid] = file_size
        for m in _CLASS_RE_DOUBLE.finditer(code):
            class_counter[m.group(1)] += 1
        for m in _CLASS_RE_SINGLE.finditer(code):
            class_counter[m.group(1)] += 1
        jsx_responses.append({
            "rel": rel,
            "nodeId": nid,
            "root": root,
            "raw_text": raw_text,
            "bytes": file_size,
            "defs": defs,
        })
        inferred_nodes[nid] = {
            "tool": "get_design_context",
            "file": rel,
            "bytes": file_size,
            "kind": "jsx",
        }

    if meta_root_id is None and not jsx_responses and not raw_files_out:
        raise BuildError(f"no metadata or get_design_context responses found in {raw_dir}")

    # ---- assign identities to JSX elements ----------------------------------
    reserved_ids = set(meta_nodes.keys())
    assigned_jsx_ids = set()
    for resp_idx, resp in enumerate(jsx_responses):
        root = resp["root"]
        fetched_root_id = resp["nodeId"] or jsx.data_node_id(root) or f"root{resp_idx}"
        element_ids: Dict[int, str] = {}
        used_local = set()
        counter = [0]

        def walk_ids(el: jsx.Element, is_root: bool = False):
            idx = counter[0]
            counter[0] += 1
            did = jsx.data_node_id(el)
            if did:
                candidate = did
            elif is_root and resp["nodeId"]:
                candidate = resp["nodeId"]
            else:
                candidate = None
            if candidate:
                # Duplicate data-node-id within JSX responses must stay unique.
                if candidate in used_local or candidate in assigned_jsx_ids:
                    candidate = None
            if not candidate:
                base = f"~{fetched_root_id}#{idx}"
                candidate = base
                suffix = 1
                while candidate in used_local or candidate in reserved_ids:
                    candidate = f"{base}-{suffix}"
                    suffix += 1
            used_local.add(candidate)
            element_ids[id(el)] = candidate
            for child in el.children:
                walk_ids(child, False)

        walk_ids(root, True)
        assigned_jsx_ids.update(used_local)
        resp["elementIds"] = element_ids
        resp["rootAssignedId"] = element_ids.get(id(root), fetched_root_id)

    jsx_by_node: Dict[str, dict] = {}
    for resp in jsx_responses:
        jsx_by_node[resp["nodeId"]] = resp
        rid = resp["rootAssignedId"]
        if rid and rid not in jsx_by_node:
            jsx_by_node[rid] = resp

    # ---- unified tree --------------------------------------------------------
    root_id = meta_root_id
    if not root_id:
        if manifest and manifest.get("rootNodeId"):
            candidate = str(manifest["rootNodeId"])
            if any(r["nodeId"] == candidate or r["rootAssignedId"] == candidate for r in jsx_responses):
                root_id = candidate
    if not root_id and jsx_responses:
        first = jsx_responses[0]
        root_id = first["rootAssignedId"] or first["nodeId"]
    if not root_id and manifest and manifest.get("rootNodeId"):
        root_id = str(manifest["rootNodeId"])
    if not root_id:
        raise BuildError("unable to determine root node id")

    nodes_out: Dict[str, dict] = {}
    search_out: List[dict] = []
    seen_search = set()
    counted_jsx_elements = 0
    visited_responses = set()

    def add_search(nid: str, typ: str, text: str):
        if not text:
            return
        key = (nid, typ, text)
        if key in seen_search:
            return
        seen_search.add(key)
        search_out.append({"id": nid, "type": typ, "text": text})

    def jsx_text_parts(el: jsx.Element) -> List[str]:
        return jsx.visible_text_parts(el)

    def register_node(node: dict, texts: List[str]):
        nodes_out[node["id"]] = node
        if node.get("name"):
            add_search(node["id"], "name", node["name"])
        for t in texts:
            add_search(node["id"], "text", t)

    def make_jsx_node(el: jsx.Element, parent_id: Optional[str], resp: dict,
                      forced_id: Optional[str] = None, meta: Optional[dict] = None) -> str:
        nonlocal counted_jsx_elements
        nid = forced_id or resp["elementIds"].get(id(el))
        if not nid:
            nid = f"~{resp['nodeId']}#x"
        if nid in nodes_out:
            return nid
        counted_jsx_elements += 1
        raw_text = resp["raw_text"]
        rel = resp["rel"]
        texts = jsx_text_parts(el)
        tag = None if el.tag == "#fragment" else el.tag
        if meta is None and nid in meta_nodes:
            meta = meta_nodes[nid]
        if meta is not None:
            name = meta.get("name") or jsx.data_name(el) or (tag or "")
            kind = meta.get("kind") or "element"
            meta_obj = dict(meta.get("meta") or {})
            hidden = bool(meta.get("hidden", False))
            source = "both"
        else:
            dn = jsx.data_name(el)
            name = dn if dn else (tag or "")
            kind = "component" if (tag and tag[0].isupper()) else "element"
            meta_obj = {}
            hidden = False
            source = "jsx"
        node = {
            "id": nid,
            "name": name,
            "kind": kind,
            "tag": tag,
            "parent": parent_id,
            "children": [],
            "bytes": _span_bytes(raw_text, el),
            "childCount": 0,
            "hidden": hidden,
            "meta": meta_obj,
            "source": source,
            "hasJsx": True,
            "span": _span_for(rel, el),
        }
        if texts:
            joined = " ".join(texts)
            node["text"] = joined[:200]
        register_node(node, texts)

        child_ids: List[str] = []
        for child in el.children:
            cid = make_jsx_node(child, nid, resp)
            if cid not in child_ids:
                child_ids.append(cid)
        child_ids.extend(append_missing_meta_children(el, resp, meta, nid, child_ids))
        node["children"] = child_ids
        node["childCount"] = len(child_ids)
        return nid

    def append_missing_meta_children(el: jsx.Element, resp: dict, meta: Optional[dict],
                                     parent_id: str, existing_ids: List[str]) -> List[str]:
        if meta is None:
            return []
        mid = meta["id"]
        meta_def = meta_nodes.get(mid)
        if not meta_def or not meta_def["children"]:
            return []
        subtree_ids = set()
        for sub in jsx.iter_elements([el]):
            sid = resp["elementIds"].get(id(sub))
            if sid:
                subtree_ids.add(sid)
            did = jsx.data_node_id(sub)
            if did:
                subtree_ids.add(did)
        appended: List[str] = []
        for mcid in meta_def["children"]:
            if mcid in subtree_ids or mcid in nodes_out:
                continue
            cid = convert_meta_node(mcid, parent_id)
            if cid not in existing_ids and cid not in appended:
                appended.append(cid)
        return appended

    def convert_meta_node(mid: str, parent_id: Optional[str]) -> str:
        if mid in nodes_out:
            return mid
        meta_def = meta_nodes.get(mid)
        if meta_def is None:
            return mid
        resp = jsx_by_node.get(mid)
        if resp is not None and id(resp["root"]) not in visited_responses:
            visited_responses.add(id(resp["root"]))
            root_el = resp["root"]
            assigned_root = resp["rootAssignedId"]
            if jsx_by_node.get(assigned_root) is not resp:
                resp = dict(resp)
            # Root element represents this metadata node; its own meta is mid.
            # Temporarily use meta for mid; children map through JSX.
            node_id = make_jsx_node(root_el, parent_id, resp, forced_id=mid, meta=meta_def)
            return node_id
        if resp is not None and id(resp["root"]) in visited_responses:
            # Response already converted elsewhere; avoid duplicate.
            if mid in nodes_out:
                return mid

        node = {
            "id": mid,
            "name": meta_def.get("name") or "",
            "kind": meta_def.get("kind") or "element",
            "tag": None,
            "parent": parent_id,
            "children": [],
            "bytes": fetched_raw_bytes.get(mid, 0),
            "childCount": 0,
            "hidden": bool(meta_def.get("hidden", False)),
            "meta": dict(meta_def.get("meta") or {}),
            "source": "meta",
            "hasJsx": False,
            "span": None,
        }
        register_node(node, [])
        child_ids: List[str] = []
        for mcid in meta_def.get("children") or []:
            cid = convert_meta_node(mcid, mid)
            if cid and cid not in child_ids:
                child_ids.append(cid)
        node["children"] = child_ids
        node["childCount"] = len(child_ids)
        return mid


    if meta_root_id is not None:
        convert_meta_node(meta_root_id, None)
        # Attach any JSX responses whose root id did not appear in metadata tree.
        for resp in jsx_responses:
            rid = resp["rootAssignedId"]
            if id(resp["root"]) in visited_responses or rid in nodes_out:
                continue
            visited_responses.add(id(resp["root"]))
            cid = make_jsx_node(resp["root"], root_id, resp, forced_id=rid)
            rn = nodes_out.get(root_id)
            if rn is not None and cid not in rn["children"]:
                rn["children"].append(cid)
                rn["childCount"] = len(rn["children"])
    else:
        chosen = None
        for resp in jsx_responses:
            if resp["nodeId"] == root_id or resp["rootAssignedId"] == root_id:
                chosen = resp
                break
        if chosen is None and jsx_responses:
            chosen = jsx_responses[0]
            root_id = chosen["rootAssignedId"] or chosen["nodeId"]
        if chosen is not None:
            visited_responses.add(id(chosen["root"]))
            make_jsx_node(chosen["root"], None, chosen, forced_id=root_id)
            for resp in jsx_responses:
                rid = resp["rootAssignedId"]
                if id(resp["root"]) in visited_responses or rid in nodes_out:
                    continue
                visited_responses.add(id(resp["root"]))
                cid = make_jsx_node(resp["root"], root_id, resp, forced_id=rid)
                rn = nodes_out.get(root_id)
                if rn is not None and cid not in rn["children"]:
                    rn["children"].append(cid)
                    rn["childCount"] = len(rn["children"])
    # ---- classes.json -------------------------------------------------------------
    series = [
        {"class": cls, "count": cnt, "bytes": cnt * len(cls.encode("utf-8"))}
        for cls, cnt in class_counter.items()
    ]
    series.sort(key=lambda s: (-s["count"], s["class"]))
    classes_obj = {"series": series}
    classes_bytes = json.dumps(classes_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    # ---- manifest / stats ---------------------------------------------------------
    if manifest is not None:
        task_obj = copy.deepcopy(manifest)
        task_obj.setdefault("rootNodeId", root_id)
    else:
        task_obj = {
            "version": 1,
            "task": task_dir.name,
            "rootNodeId": root_id,
            "transport": "fixture",
            "nodes": inferred_nodes,
        }

    stats = {
        "metaNodes": len(meta_nodes),
        "jsxElements": counted_jsx_elements,
        "nodes": len(nodes_out),
        "searchEntries": len(search_out),
        "rawBytes": raw_bytes_total,
        "buildBytes": 0,
    }
    doc = {
        "version": 1,
        "rootId": root_id,
        "task": task_obj,
        "rawFiles": {k: raw_files_out[k] for k in sorted(raw_files_out)},
        "nodes": nodes_out,
        "search": search_out,
        "stats": stats,
    }

    # Iterate until buildBytes equals serialized document size.
    doc_bytes = b""
    for _ in range(6):
        doc_bytes = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        size = len(doc_bytes)
        if stats["buildBytes"] == size:
            break
        stats["buildBytes"] = size
    doc_bytes = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if stats["buildBytes"] != len(doc_bytes):
        stats["buildBytes"] = len(doc_bytes)
        doc_bytes = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    doc_path = task_dir / paths.DOCUMENT_REL
    classes_path = task_dir / paths.CLASSES_REL
    _atomic_write(classes_path, classes_bytes)
    _atomic_write(doc_path, doc_bytes)

    return {
        "ok": True,
        "taskDir": str(task_dir),
        "rootId": root_id,
        "stats": stats,
        "document": paths.DOCUMENT_REL,
        "documentBytes": len(doc_bytes),
        "classes": paths.CLASSES_REL,
        "classesBytes": len(classes_bytes),
    }


build = build_task


def cmd_build(args) -> int:
    try:
        tr = paths.tmp_root(getattr(args, "tmp_root", None))
        task_dir = paths.resolve_task_dir(getattr(args, "task", None), tr)
        if not task_dir.is_dir():
            raise BuildError(f"task directory not found: {task_dir}")
        summary = build_task(task_dir, force=bool(getattr(args, "force", False)))
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, separators=(",", ":")) + "\n")
        return 0
    except Exception as exc:
        sys.stderr.write(f"figma-boy build: {exc}\n")
        return 1

