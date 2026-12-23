"""Local HTTP bridge server that pumps the fetch queue via OpenCode tools.figma."""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

from . import figma_url, paths
from .fetch import FetchPlan, derive_task_name


class BridgeState:
    def __init__(self, plan: FetchPlan):
        self.plan = plan
        self.lock = threading.Lock()
        self.last_activity = time.monotonic()
        self.stopping = False

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def reset_idle(self) -> None:
        self.last_activity = time.monotonic()

    def _find_call(self, call_id: str) -> Optional[dict]:
        return self.plan.find_call(call_id)

    def next_call(self) -> dict:
        with self.lock:
            call = self.plan.next_call()
            if call is None:
                return {"done": True, "pending": 0}
            return {"done": False, "call": call}

    def next_batch(self, limit: int = 4) -> dict:
        with self.lock:
            calls = self.plan.reserve_batch(limit)
            pending = self.plan.pending_count()
            if not calls and pending == 0:
                return {"done": True, "pending": 0, "calls": []}
            return {"done": False, "pending": pending, "calls": calls}

    def ingest(self, body: Any) -> tuple:
        if not isinstance(body, dict):
            return 400, {"ok": False, "error": "request body must be a JSON object"}
        call_id = body.get("id")
        if not isinstance(call_id, str) or not call_id:
            return 400, {"ok": False, "error": "missing call id"}
        if "result" not in body:
            return 400, {"ok": False, "error": "missing result"}
        tool = body.get("tool")
        if not isinstance(tool, str) or not tool:
            return 400, {"ok": False, "error": "missing tool"}
        with self.lock:
            call = self._find_call(call_id)
            if call is None:
                return 400, {"ok": False, "error": f"unknown or stale call id: {call_id}"}
            if tool != call.get("tool"):
                return 400, {
                    "ok": False,
                    "error": f"tool mismatch for {call_id}: expected {call.get('tool')}",
                }
            try:
                result = self.plan.ingest(call_id, body["result"])
            except ValueError as exc:
                return 400, {"ok": False, "error": str(exc)}
            return 200, result

    def summary(self) -> dict:
        with self.lock:
            return self.plan.summary(include_done=True)


class BridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, state: BridgeState):
        super().__init__(addr, handler)
        self.state = state

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        return


class BridgeHandler(BaseHTTPRequestHandler):
    server: BridgeHTTPServer

    def log_message(self, format, *args):  # noqa: A002
        return

    def log_request(self, code="-", size="-"):
        return

    def log_error(self, format, *args):  # noqa: A002
        return

    def _send_json(self, code: int, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _path(self) -> str:
        raw = self.path.split("?", 1)[0]
        return raw.rstrip("/") or "/"

    def _batch_limit(self) -> int:
        query = parse_qs(urlsplit(self.path).query)
        raw = (query.get("limit") or ["4"])[0]
        try:
            limit = int(raw)
        except (TypeError, ValueError):
            limit = 4
        return max(1, min(8, limit))

    def do_GET(self):  # noqa: N802
        self.server.state.touch()
        path = self._path()
        if path == "/next":
            self._send_json(200, self.server.state.next_call())
        elif path == "/next-batch":
            self._send_json(200, self.server.state.next_batch(self._batch_limit()))
        elif path == "/summary":
            self._send_json(200, self.server.state.summary())
        elif path == "/health":
            self._send_json(200, {"ok": True})
        else:
            self._send_json(404, {"ok": False, "error": f"not found: {path}"})

    def _read_json_body(self) -> Any:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON body: {exc}") from exc

    def do_POST(self):  # noqa: N802
        self.server.state.touch()
        path = self._path()
        if path == "/shutdown":
            self._send_json(200, {"ok": True})
            state = self.server.state
            state.stopping = True
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if path == "/ingest":
            try:
                body = self._read_json_body()
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            code, obj = self.server.state.ingest(body)
            self._send_json(code, obj)
            return
        self._send_json(404, {"ok": False, "error": f"not found: {path}"})


def _watchdog(server: BridgeHTTPServer, state: BridgeState, timeout: float) -> None:
    if timeout <= 0:
        return
    step = min(1.0, max(0.05, timeout / 4.0))
    while not state.stopping:
        time.sleep(step)
        if state.stopping:
            return
        if time.monotonic() - state.last_activity >= timeout:
            state.stopping = True
            try:
                server.shutdown()
            except Exception:
                pass
            return


def _err_json(msg: str) -> None:
    sys.stderr.write(
        json.dumps({"ok": False, "error": msg}, ensure_ascii=False, separators=(",", ":")) + "\n"
    )


def cmd_bridge(args) -> int:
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

    url_info = dict(url_info)
    url_info["taskName"] = task_dir.name
    try:
        plan = FetchPlan(
            task_dir, url_info, transport="bridge",
            max_nodes=int(getattr(args, "max_nodes", 100) or 100),
            force=bool(getattr(args, "force", False)),
            desktop=False,
            expand_all=bool(getattr(args, "expand_all", False)),
            node_ids=getattr(args, "node_id", None),
        )
    except Exception as exc:
        _err_json(str(exc))
        return 2

    host = getattr(args, "host", "127.0.0.1") or "127.0.0.1"
    port = int(getattr(args, "port", 3879) or 0)
    state = BridgeState(plan)
    try:
        server = BridgeHTTPServer((host, port), BridgeHandler, state)
    except OSError as exc:
        _err_json(f"cannot bind {host}:{port}: {exc}")
        return 2

    actual_port = server.server_address[1]
    listening = f"http://{host}:{actual_port}"
    sys.stdout.write(
        json.dumps(
            {
                "ok": True,
                "listening": listening,
                "task": plan.task_name,
                "taskDir": str(plan.task_dir),
                "node": plan.mode,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n"
    )
    sys.stdout.flush()

    idle_timeout = float(getattr(args, "idle_timeout", 900) or 0)
    if idle_timeout > 0:
        threading.Thread(
            target=_watchdog, args=(server, state, idle_timeout), daemon=True
        ).start()

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        state.stopping = True
        try:
            server.server_close()
        except Exception:
            pass
    return 0

