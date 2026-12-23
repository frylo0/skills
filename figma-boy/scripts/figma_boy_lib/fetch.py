"""Shared fetch planner/queue plus direct MCP fetch command."""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import figma_url, jsx, meta_xml, paths
from .build import build_task
from .mcp_client import MCPClient, MCPError, extract_text, is_desktop_url, tool_args

DEFAULT_MCP_URL = "http://127.0.0.1:3845/mcp"
BRIDGE_HINT = (
    "start 'figma-boy bridge --url <figma-url>' and pump each /next call via "
    "OpenCode tools.figma (see references/fetch.md)"
)


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def _atomic_write(path: Path, data: bytes) -> None:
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


def _write_manifest(manifest: dict, task_dir: Path) -> None:
    data = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write(task_dir / "task.json", data)


def _raw_bytes(task_dir: Path) -> int:
    raw = task_dir / "raw"
    if not raw.is_dir():
        return 0
    total = 0
    for p in raw.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def _detect_kind(text: str) -> str:
    return "sparse" if jsx.is_sparse_response(text) else "jsx"


def derive_task_name(url_info: dict) -> str:
    safe = paths.safe_node_id(url_info.get("nodeId") or "root")
    if len(safe) > 48:
        safe = safe[:48]
    return f"figma-{safe}"


class FetchPlan:
    """Queue planner shared by direct fetch and the bridge server."""

    def __init__(self, task_dir: os.PathLike | str, url_info: dict,
                 transport: str = "direct", max_nodes: int = 100,
                 force: bool = False, desktop: bool = False,
                 auto_build: bool = True, expand_all: bool = False,
                 node_ids: Optional[List[str]] = None):
        self.task_dir = paths.ensure_task_dir(task_dir)
        self.url_info = dict(url_info)
        self.transport = transport
        self.max_nodes = max(1, int(max_nodes))
        self.force = bool(force)
        self.desktop = bool(desktop)
        self.auto_build = bool(auto_build)
        self.expand_all = bool(expand_all)
        self.mode = "expand-all" if self.expand_all else "lazy"
        self.node_ids = [
            figma_url.normalize_node_id(str(n))
            for n in (node_ids or [])
            if str(n).strip()
        ]

        self.file_key = self.url_info.get("fileKey")
        self.root_id = self.url_info.get("nodeId")
        self.task_name = self.url_info.get("taskName") or derive_task_name(self.url_info)

        self.manifest = self._init_manifest()
        self.queue: List[dict] = []
        self.current: Optional[dict] = None
        self.reserved: Dict[str, dict] = {}
        self._call_seq = 0
        self._handled: set = set()
        self._processed_sparse: set = set()
        self.calls = 0
        self._built = False
        self._building = False
        self._build_attempted = False
        self._build_result: Optional[dict] = None
        self._build_error: Optional[str] = None

        # Preload existing nodes/files for resume.
        if not self.force:
            self._preload_existing()
        # Initial queue: metadata root, plus design context only in eager mode
        # or for explicitly requested nodes.
        self._enqueue_metadata_root()
        if self.expand_all:
            self._enqueue_design_root()
        for nid in self.node_ids:
            self._enqueue_design_node(nid, explicit=True)
        _write_manifest(self.manifest, self.task_dir)

    # ---- manifest -------------------------------------------------------------
    def _init_manifest(self) -> dict:
        existing = None
        p = self.task_dir / "task.json"
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    existing = data
            except Exception:
                existing = None
        if existing and not self.force:
            manifest = existing
        else:
            manifest = {}
        manifest.setdefault("version", 1)
        manifest["task"] = self.task_name
        manifest["url"] = self.url_info.get("url")
        manifest["fileKey"] = self.file_key
        manifest["rootNodeId"] = self.root_id
        manifest.setdefault("createdAt", _now_iso())
        manifest["fetchedAt"] = _now_iso()
        manifest["transport"] = self.transport
        manifest["node"] = self.mode
        manifest.setdefault("metadataFile", paths.METADATA_REL)
        if not isinstance(manifest.get("nodes"), dict):
            manifest["nodes"] = {}
        if self.force:
            manifest["nodes"] = {}
        return manifest

    def _preload_existing(self) -> None:
        nodes = self.manifest.get("nodes", {})
        for nid, entry in list(nodes.items()):
            if not isinstance(entry, dict):
                continue
            rel = entry.get("file")
            if rel and (self.task_dir / rel).is_file():
                self._handled.add(str(nid))
        # Root design context existing (even if manifest lacks entry).
        root_rel = paths.raw_rel(self.root_id, "get_design_context")
        root_path = self.task_dir / root_rel
        if root_path.is_file():
            self._handled.add(self.root_id)
            if self.root_id not in nodes:
                try:
                    text = root_path.read_text(encoding="utf-8", errors="replace")
                    kind = _detect_kind(text)
                    nodes[self.root_id] = {
                        "tool": "get_design_context",
                        "file": root_rel,
                        "bytes": root_path.stat().st_size,
                        "kind": kind,
                    }
                except OSError:
                    pass
        # Seed children from an existing sparse root response (eager only).
        if self.expand_all:
            try:
                text = root_path.read_text(encoding="utf-8", errors="replace")
                if jsx.is_sparse_response(text):
                    self._process_sparse_text(text, self.root_id)
            except Exception:
                pass

    # ---- queue ---------------------------------------------------------------
    def _next_call_id(self) -> str:
        self._call_seq += 1
        return f"c{self._call_seq}"

    def _make_args(self, tool: str, node_id: str) -> dict:
        return tool_args(tool, node_id, self.file_key, desktop=self.desktop)

    def _enqueue_metadata_root(self) -> None:
        rel = paths.METADATA_REL
        target = self.task_dir / rel
        if not self.force and target.is_file():
            return
        call = {
            "id": self._next_call_id(),
            "tool": "get_metadata",
            "args": self._make_args("get_metadata", self.root_id),
            "saveAs": rel,
        }
        self.queue.append(call)

    def _enqueue_design_root(self) -> None:
        if self.root_id in self._handled:
            return
        self._enqueue_design_node(self.root_id)

    def _enqueue_design_node(self, node_id: str, explicit: bool = False) -> bool:
        nid = str(node_id)
        if not nid or nid.startswith("~meta"):
            return False
        if nid in self._handled:
            return False
        rel = paths.raw_rel(nid, "get_design_context")
        target = self.task_dir / rel
        if not self.force and target.is_file():
            self._handled.add(nid)
            return False
        # Root and explicitly requested nodes are always allowed;
        # auto-expanded children respect the node budget.
        if not explicit and nid != self.root_id and len(self._handled) >= self.max_nodes:
            return False
        self._handled.add(nid)
        call = {
            "id": self._next_call_id(),
            "tool": "get_design_context",
            "args": self._make_args("get_design_context", nid),
            "saveAs": rel,
        }
        self.queue.append(call)
        return True

    def _process_sparse_text(self, text: str, parent_id: str) -> List[str]:
        if parent_id in self._processed_sparse:
            return []
        self._processed_sparse.add(parent_id)
        try:
            root_obj, _ = meta_xml.parse_metadata(text)
        except Exception:
            return []
        added: List[str] = []
        for child in root_obj.get("children") or []:
            cid = child.get("id")
            kind = str(child.get("kind") or "").lower()
            if not cid:
                continue
            if kind == "vector":
                continue
            if self._enqueue_design_node(cid):
                added.append(cid)
        return added

    def next_call(self) -> Optional[dict]:
        if self.current is not None:
            return dict(self.current)
        if not self.queue:
            return None
        self.current = self.queue.pop(0)
        return dict(self.current)

    def reserve_batch(self, limit: int = 4) -> List[dict]:
        try:
            n = int(limit)
        except (TypeError, ValueError):
            n = 4
        if n <= 0:
            return []
        batch: List[dict] = []
        if self.current is not None and len(batch) < n:
            call = self.current
            self.current = None
            self.reserved[call["id"]] = call
            batch.append(dict(call))
        while len(batch) < n and self.queue:
            call = self.queue.pop(0)
            self.reserved[call["id"]] = call
            batch.append(dict(call))
        return batch

    def pending_count(self) -> int:
        return (
            len(self.queue)
            + (1 if self.current is not None else 0)
            + len(self.reserved)
        )

    def find_call(self, call_id: str) -> Optional[dict]:
        if self.current is not None and self.current.get("id") == call_id:
            return self.current
        for call in self.queue:
            if call.get("id") == call_id:
                return call
        return self.reserved.get(call_id)

    # ---- ingest -------------------------------------------------------------
    def _take_call(self, call_id: str) -> dict:
        if self.current is not None and self.current.get("id") == call_id:
            call = self.current
            self.current = None
            return call
        for idx, call in enumerate(self.queue):
            if call.get("id") == call_id:
                return self.queue.pop(idx)
        call = self.reserved.pop(call_id, None)
        if call is not None:
            return call
        raise ValueError(f"unknown or stale call id: {call_id}")

    def ingest(self, call_id: str, result: Any) -> dict:
        call = self._take_call(call_id)
        tool = call["tool"]
        rel = call["saveAs"]
        text = extract_text(result)
        data = text.encode("utf-8")
        target = self.task_dir / rel
        _atomic_write(target, data)
        size = len(data)
        self.calls += 1
        self.manifest["fetchedAt"] = _now_iso()

        if tool == "get_metadata":
            self.manifest["metadataFile"] = rel
            try:
                root_obj, _ = meta_xml.parse_metadata(text)
                rid = root_obj.get("id")
                if rid and not self.manifest.get("rootNodeId"):
                    self.manifest["rootNodeId"] = rid
            except Exception:
                pass
            _write_manifest(self.manifest, self.task_dir)
        else:
            kind = _detect_kind(text)
            node_id = call.get("nodeId") or call["args"].get("nodeId") or self.root_id
            node_id = str(node_id)
            if kind == "sparse" and self.expand_all:
                self._process_sparse_text(text, node_id)
            self.manifest.setdefault("nodes", {})[node_id] = {
                "tool": tool,
                "file": rel,
                "bytes": size,
                "kind": kind,
            }
            _write_manifest(self.manifest, self.task_dir)
            self._handled.add(node_id)

        return {
            "ok": True,
            "id": call_id,
            "saved": rel,
            "bytes": size,
            "pending": self.pending_count(),
        }

    # ---- build/summary -----------------------------------------------------
    def maybe_build(self) -> None:
        if self._built or self._building:
            return
        if self.pending_count() > 0:
            return
        if not self.auto_build:
            return
        self._building = True
        self._build_attempted = True
        try:
            self._build_result = build_task(self.task_dir, force=False)
            self._build_error = None
        except Exception as exc:
            self._build_result = None
            self._build_error = str(exc)
        finally:
            self._building = False
            self._built = True

    def summary(self, include_done: bool = False) -> dict:
        pending = self.pending_count()
        done = pending == 0
        if done:
            self.maybe_build()
        out = {
            "ok": self._build_error is None,
            "task": self.task_name,
            "taskDir": str(self.task_dir),
            "fileKey": self.file_key,
            "rootNodeId": self.root_id,
            "node": self.mode,
        }
        if include_done:
            out["done"] = done
            out["pending"] = pending
        out["calls"] = self.calls
        out["nodesFetched"] = len(self.manifest.get("nodes") or {})
        out["rawBytes"] = _raw_bytes(self.task_dir)
        if self._build_result is not None:
            out["build"] = {
                "ok": True,
                "rootId": self._build_result.get("rootId"),
                "stats": self._build_result.get("stats"),
                "document": self._build_result.get("document"),
                "documentBytes": self._build_result.get("documentBytes"),
                "classesBytes": self._build_result.get("classesBytes"),
            }
        elif self._build_error is not None:
            out["build"] = {"ok": False, "error": self._build_error}
        else:
            out["build"] = None
        if self._build_error is not None:
            out["ok"] = False
        return out


# ---- direct fetch CLI --------------------------------------------------
def _err_json(msg: str, hint: Optional[str] = None, code: Optional[str] = None) -> None:
    obj: Dict[str, Any] = {"ok": False, "error": msg}
    if code:
        obj["code"] = code
    if hint:
        obj["hint"] = hint
    sys.stderr.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")


def _run_direct_plan(plan: FetchPlan, mcp_url: str, token: Optional[str],
                     timeout_ms: int) -> int:
    client = MCPClient(mcp_url, token=token, timeout_ms=timeout_ms)
    try:
        client.initialize()
        while True:
            call = plan.next_call()
            if call is None:
                break
            result = client.call_tool(call["tool"], call["args"])
            plan.ingest(call["id"], result)
    except MCPError as exc:
        _err_json(str(exc), hint=BRIDGE_HINT, code="mcp_error")
        return 2
    except KeyboardInterrupt:
        _err_json("interrupted", code="interrupted")
        return 130
    except Exception as exc:
        _err_json(str(exc))
        return 2

    summary = plan.summary()
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, separators=(",", ":")) + "\n")
    return 0 if summary.get("ok") else 1


def _direct_mcp_config(args) -> Tuple[str, Optional[str], int]:
    mcp_url = (
        getattr(args, "mcp_url", None)
        or os.environ.get("FIGMA_MCP_URL")
        or DEFAULT_MCP_URL
    )
    token = getattr(args, "token", None) or os.environ.get("FIGMA_MCP_TOKEN")
    timeout_ms = int(getattr(args, "timeout_ms", 30000) or 30000)
    return mcp_url, token, timeout_ms


def cmd_fetch(args) -> int:
    try:
        url_info = figma_url.parse_figma_url(args.url)
    except Exception as exc:
        _err_json(str(exc))
        return 2
    try:
        tr = paths.tmp_root(getattr(args, "tmp_root", None))
        task_arg = getattr(args, "task", None) or derive_task_name(url_info)
        task_dir = paths.resolve_task_dir(task_arg, tr)
    except Exception as exc:
        _err_json(str(exc))
        return 2

    mcp_url, token, timeout_ms = _direct_mcp_config(args)
    desktop = is_desktop_url(mcp_url)

    url_info = dict(url_info)
    url_info["taskName"] = paths.resolve_task_dir(
        getattr(args, "task", None), tr
    ).name if getattr(args, "task", None) else derive_task_name(url_info)
    try:
        plan = FetchPlan(
            task_dir, url_info, transport="direct",
            max_nodes=int(getattr(args, "max_nodes", 100) or 100),
            force=bool(getattr(args, "force", False)),
            desktop=desktop,
            expand_all=bool(getattr(args, "expand_all", False)),
        )
    except Exception as exc:
        _err_json(str(exc))
        return 2

    return _run_direct_plan(plan, mcp_url, token, timeout_ms)


def cmd_fetch_node(args) -> int:
    try:
        tr = paths.tmp_root(getattr(args, "tmp_root", None))
        task_dir = paths.resolve_task_dir(args.task, tr)
    except Exception as exc:
        _err_json(str(exc))
        return 2

    manifest_path = task_dir / "task.json"
    if not manifest_path.is_file():
        _err_json(f"task manifest not found: {manifest_path}")
        return 2
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        _err_json(f"invalid task manifest: {exc}")
        return 2
    if not isinstance(manifest, dict):
        _err_json("invalid task manifest: expected JSON object")
        return 2

    file_key = manifest.get("fileKey")
    root_id = manifest.get("rootNodeId")
    url = manifest.get("url")
    if (not file_key or not root_id) and url:
        try:
            parsed = figma_url.parse_figma_url(url)
            file_key = file_key or parsed.get("fileKey")
            root_id = root_id or parsed.get("nodeId")
            url = url or parsed.get("url")
        except Exception:
            pass
    if not file_key or not root_id:
        _err_json("task manifest missing fileKey/rootNodeId")
        return 2

    node_ids: List[str] = []
    for raw in getattr(args, "node_id", None) or []:
        nid = figma_url.normalize_node_id(str(raw))
        if not nid:
            _err_json("empty node id")
            return 2
        node_ids.append(nid)
    if not node_ids:
        _err_json("no node ids requested")
        return 2

    mcp_url, token, timeout_ms = _direct_mcp_config(args)
    desktop = is_desktop_url(mcp_url)
    url_info = {
        "url": url,
        "fileKey": file_key,
        "nodeId": root_id,
        "taskName": task_dir.name,
    }
    try:
        plan = FetchPlan(
            task_dir, url_info, transport="direct",
            force=bool(getattr(args, "force", False)),
            desktop=desktop,
            expand_all=False,
            node_ids=node_ids,
        )
    except Exception as exc:
        _err_json(str(exc))
        return 2

    return _run_direct_plan(plan, mcp_url, token, timeout_ms)

