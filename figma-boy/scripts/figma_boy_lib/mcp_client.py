"""Minimal stdlib MCP JSON-RPC client (streamable HTTP: JSON or SSE)."""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from .figma_url import normalize_node_id


class MCPError(RuntimeError):
    """Error from MCP transport / JSON-RPC."""


def is_desktop_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        host = ""
    return host in ("localhost", "127.0.0.1", "::1")


def tool_args(tool: str, node_id: str, file_key: Optional[str] = None,
              desktop: bool = False) -> Dict[str, Any]:
    """Build MCP tool arguments. Remote includes fileKey; desktop stays minimal."""
    nid = normalize_node_id(str(node_id))
    args: Dict[str, Any] = {
        "nodeId": nid,
        "clientLanguages": "typescript",
        "clientFrameworks": "react",
    }
    if not desktop and file_key:
        args["fileKey"] = file_key
    if tool == "get_design_context" and not desktop:
        args["excludeScreenshot"] = True
        args["skillNames"] = "figma-design-to-code"
    return args


def _content_texts(result: Any) -> Optional[str]:
    """Extract text from a structured result; None when nothing usable found."""
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        parts = [_content_texts(item) for item in result]
        parts = [p for p in parts if p]
        return "\n".join(parts) if parts else None
    if isinstance(result, dict):
        content = result.get("content")
        if isinstance(content, list):
            out: List[str] = []
            for item in content:
                if isinstance(item, dict):
                    typ = item.get("type")
                    if typ == "text":
                        txt = item.get("text")
                        if isinstance(txt, str):
                            out.append(txt)
                    elif typ == "image" or "image" in str(typ or ""):
                        out.append("<!-- omitted embedded image -->")
                    else:
                        txt = item.get("text")
                        if isinstance(txt, str):
                            out.append(txt)
                elif isinstance(item, str):
                    out.append(item)
            if out:
                return "\n".join(out)
        for key in ("result", "output", "data"):
            if key in result and result.get(key) is not None:
                inner = _content_texts(result[key])
                if inner is not None:
                    return inner
    return None


def extract_text(result: Any) -> str:
    """Join content[] text parts, omit images, fallback to pretty JSON."""
    if isinstance(result, str):
        return result
    extracted = _content_texts(result)
    if extracted is not None:
        return extracted
    try:
        return json.dumps(result, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(result)


def _parse_sse(body: str) -> Any:
    """Parse SSE data payloads; return JSON-RPC message with result/error."""
    events: List[str] = []
    buf: List[str] = []
    for raw_line in body.split("\n"):
        line = raw_line.rstrip("\r")
        if line == "":
            if buf:
                events.append("\n".join(buf))
                buf = []
            continue
        if line.startswith("data:"):
            val = line[5:]
            if val.startswith(" "):
                val = val[1:]
            buf.append(val)
    if buf:
        events.append("\n".join(buf))

    messages: List[Any] = []
    for ev in events:
        try:
            messages.append(json.loads(ev))
        except json.JSONDecodeError:
            continue
    # Flatten batch arrays.
    flat: List[Any] = []
    for m in messages:
        if isinstance(m, list):
            flat.extend(m)
        else:
            flat.append(m)
    for m in flat:
        if isinstance(m, dict) and ("result" in m or "error" in m):
            return m
    if flat:
        return flat[-1]
    raise MCPError("no JSON-RPC message found in SSE response")


def parse_response_body(body: str, content_type: str = "") -> Any:
    """Parse bare JSON or SSE response body into a JSON-RPC message."""
    stripped = body.strip()
    if not stripped:
        raise MCPError("empty MCP response body")
    ctype_l = (content_type or "").lower()
    if "text/event-stream" in ctype_l or stripped.startswith(("data:", "event:", "id:")) \
        or "\ndata:" in body or "\r\ndata:" in body:
        return _parse_sse(body)
    try:
        msg = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise MCPError(f"invalid JSON from MCP: {exc}") from exc
    if isinstance(msg, list):
        for m in msg:
            if isinstance(m, dict) and ("result" in m or "error" in m):
                return m
        if msg:
            return msg[-1]
    return msg


def _error_message(exc: Any) -> str:
    if isinstance(exc, dict):
        msg = exc.get("message") or json.dumps(exc, ensure_ascii=False)
        code = exc.get("code")
        return f"{msg} (code {code})" if code is not None else str(msg)
    return str(exc)


class MCPClient:
    """MCP streamable-HTTP client with session initialization."""

    def __init__(self, url: str, token: Optional[str] = None,
                 timeout_ms: int = 30000):
        self.url = url
        self.token = token
        self.timeout = max(0.1, float(timeout_ms) / 1000.0) if timeout_ms else 30.0
        self.session_id: Optional[str] = None
        self._next_id = 1
        self._initialized = False
        self.tool_calls = 0

    def _headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["mcp-session-id"] = self.session_id
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if extra:
            headers.update(extra)
        return headers

    def _post(self, payload: Dict[str, Any], notification: bool = False) -> tuple:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.url, data=data, method="POST",
                                     headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = getattr(resp, "status", 200)
                session = resp.headers.get("mcp-session-id")
                if session:
                    self.session_id = session
                body = resp.read().decode("utf-8", errors="replace")
                ctype = resp.headers.get("Content-Type", "")
                return status, body, ctype
        except urllib.error.HTTPError as exc:
            snippet = ""
            try:
                snippet = exc.read(500).decode("utf-8", errors="replace")
            except Exception:
                pass
            raise MCPError(
                f"MCP HTTP {exc.code} {exc.reason}: {snippet}".strip()
            ) from exc
        except (socket.timeout, TimeoutError) as exc:
            raise MCPError(
                f"MCP request timed out after {int(self.timeout * 1000)} ms: {self.url}"
            ) from exc
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise MCPError(
                    f"MCP request timed out after {int(self.timeout * 1000)} ms: {self.url}"
                ) from exc
            raise MCPError(f"MCP connection failed: {reason}") from exc
        except OSError as exc:
            raise MCPError(f"MCP connection failed: {exc}") from exc

    def _rpc(self, method: str, params: Dict[str, Any]) -> Any:
        rid = self._next_id
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        _status, body, ctype = self._post(payload)
        msg = parse_response_body(body, ctype)
        if not isinstance(msg, dict):
            raise MCPError(f"unexpected MCP response for {method}")
        if "error" in msg and msg["error"] is not None:
            raise MCPError(f"{method} error: {_error_message(msg['error'])}")
        return msg.get("result")

    def initialize(self) -> Dict[str, Any]:
        if self._initialized:
            return {}
        result = self._rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "figma-boy", "version": "0.1.0"},
        })
        notify = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        }
        try:
            self._post(notify, notification=True)
        except MCPError as exc:
            # Some servers reject notifications; don't fail the session for that.
            if "HTTP 4" not in str(exc) and "HTTP 5" not in str(exc):
                raise
        self._initialized = True
        return result if isinstance(result, dict) else {}

    def call_tool(self, name: str, args: Dict[str, Any]) -> Any:
        if not self._initialized:
            self.initialize()
        result = self._rpc("tools/call", {"name": name, "arguments": args})
        self.tool_calls += 1
        return result


def connect(url: str, token: Optional[str] = None, timeout_ms: int = 30000) -> MCPClient:
    client = MCPClient(url, token=token, timeout_ms=timeout_ms)
    client.initialize()
    return client

