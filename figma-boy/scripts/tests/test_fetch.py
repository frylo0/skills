"""Tests for the figma-boy MCP client + direct MCP fetch (task 03)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
OPENCODE_ROOT = SCRIPTS.parents[2]
FIXTURE = OPENCODE_ROOT / ".tmp" / "figma"
TMP_BASE = Path("/tmp/opencode/figma-boy-task03")
URL = "https://www.figma.com/design/FILEKEY/Bank?node-id=34481-253368"
ROOT_ID = "34481:253368"

from figma_boy_lib import cli, fetch as fetch_mod, mcp_client  # noqa: E402


def _safe(nid: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", nid)


def _load_fixture():
    xml_text = json.loads((FIXTURE / "res.json").read_text(encoding="utf-8"))
    nodes = {}
    for p in (FIXTURE / "nodes").glob("*.txt"):
        nodes[p.stem] = p.read_text(encoding="utf-8")
    return xml_text, nodes


class ExtractTextTests(unittest.TestCase):
    def test_content_array_omits_images(self):
        res = {"content": [
            {"type": "text", "text": "hello"},
            {"type": "image", "data": "AAAA"},
            {"type": "text", "text": "world"},
        ]}
        out = mcp_client.extract_text(res)
        self.assertIn("hello", out)
        self.assertIn("world", out)
        self.assertIn("<!-- omitted embedded image -->", out)
        self.assertNotIn("AAAA", out)

    def test_string_list_nested_and_fallback(self):
        self.assertEqual(mcp_client.extract_text("plain"), "plain")
        self.assertEqual(mcp_client.extract_text(["a", "b"]), "a\nb")
        nested = {"result": {"output": {"content": [{"type": "text", "text": "deep"}]}}}
        self.assertEqual(mcp_client.extract_text(nested), "deep")
        fb = mcp_client.extract_text({"foo": 1})
        self.assertEqual(json.loads(fb), {"foo": 1})


class ToolArgsTests(unittest.TestCase):
    def test_tool_args_remote_vs_desktop(self):
        a = mcp_client.tool_args("get_design_context", "34481-253368", "FK")
        self.assertEqual(a["nodeId"], "34481:253368")
        self.assertEqual(a["fileKey"], "FK")
        self.assertTrue(a["excludeScreenshot"])
        self.assertEqual(a["skillNames"], "figma-design-to-code")
        self.assertEqual(a["clientLanguages"], "typescript")
        self.assertEqual(a["clientFrameworks"], "react")

        m = mcp_client.tool_args("get_metadata", "1:2", "FK")
        self.assertEqual(m["fileKey"], "FK")
        self.assertNotIn("excludeScreenshot", m)

        d = mcp_client.tool_args("get_design_context", "1:2", "FK", desktop=True)
        self.assertNotIn("fileKey", d)
        self.assertNotIn("excludeScreenshot", d)
        self.assertNotIn("skillNames", d)
        self.assertTrue(mcp_client.is_desktop_url("http://127.0.0.1:3845/mcp"))
        self.assertFalse(mcp_client.is_desktop_url("https://mcp.figma.com/mcp"))


class MockMCPState:
    def __init__(self, xml_text, nodes, token=None):
        self.xml_text = xml_text
        self.nodes = nodes
        self.token = token
        self.session_id = "sess-test-1"
        self.notifications = []
        self.calls = []
        self.methods = []
        self.auth_headers = []
        self.accept_headers = []
        self.sse_count = 0
        self.fail = False


class MockMCPHandler(BaseHTTPRequestHandler):
    server: "MockMCPServer"

    def log_message(self, format, *args):  # noqa: A002
        return

    def _send(self, code, payload_bytes, ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload_bytes)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if payload_bytes:
            self.wfile.write(payload_bytes)

    def do_POST(self):  # noqa: N802
        st = self.server.state
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        req = json.loads(raw.decode("utf-8"))
        method = req.get("method")
        st.methods.append(method)
        st.accept_headers.append(self.headers.get("Accept"))
        st.auth_headers.append(self.headers.get("Authorization"))
        if st.token and self.headers.get("Authorization") != f"Bearer {st.token}":
            self._send(401, b'{"error":"unauthorized"}')
            return
        if method == "initialize":
            self._send(200, json.dumps({
                "jsonrpc": "2.0", "id": req.get("id"),
                "result": {"protocolVersion": "2024-11-05", "capabilities": {}},
            }).encode("utf-8"), extra={"mcp-session-id": st.session_id})
            return
        if method == "notifications/initialized":
            st.notifications.append(True)
            self._send(202, b"")
            return
        if method == "tools/call":
            if self.headers.get("mcp-session-id") != st.session_id:
                self._send(400, b'{"error":"missing session"}')
                return
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            node_id = args.get("nodeId")
            st.calls.append({"name": name, "args": args})
            self._handle_call(req, st, name, node_id)
            return
        self._send(200, json.dumps({
            "jsonrpc": "2.0", "id": req.get("id"),
            "error": {"code": -32601, "message": "method not found"},
        }).encode("utf-8"))

    def _handle_call(self, req, st, name, node_id):
        if name == "get_metadata":
            text = st.xml_text
        elif name == "get_design_context":
            if node_id == ROOT_ID:
                text = st.xml_text
            else:
                text = st.nodes.get(_safe(node_id or ""))
                if text is None:
                    self._send(200, json.dumps({
                        "jsonrpc": "2.0", "id": req.get("id"),
                        "error": {"code": -32000, "message": f"unknown node {node_id}"},
                    }).encode("utf-8"))
                    return
        else:
            self._send(200, json.dumps({
                "jsonrpc": "2.0", "id": req.get("id"),
                "error": {"code": -32602, "message": f"unknown tool {name}"},
            }).encode("utf-8"))
            return
        result = {"content": [{"type": "text", "text": text}]}
        payload = {"jsonrpc": "2.0", "id": req.get("id"), "result": result}
        # Mix JSON and multi-line SSE responses.
        use_sse = (name == "get_metadata") or (st.sse_count % 3 == 1)
        if use_sse:
            st.sse_count += 1
            pretty = json.dumps(payload, ensure_ascii=False, indent=2)
            body = "event: message\n" + "\n".join(
                "data: " + line for line in pretty.split("\n")
            ) + "\n\n"
            self._send(200, body.encode("utf-8"), ctype="text/event-stream")
        else:
            self._send(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"))


class MockMCPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, state):
        super().__init__(addr, MockMCPHandler)
        self.state = state

    def log_message(self, format, *args):  # noqa: A002
        return


def _run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class DirectFetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (FIXTURE / "res.json").is_file():
            raise unittest.SkipTest("fixture not available")
        TMP_BASE.mkdir(parents=True, exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=str(TMP_BASE))
        cls.root = Path(cls.tmp.name)
        xml_text, nodes = _load_fixture()
        cls.xml_text = xml_text
        cls.nodes = nodes
        cls.state = MockMCPState(xml_text, nodes, token="tok123")
        cls.server = MockMCPServer(("127.0.0.1", 0), cls.state)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.mcp_url = f"http://127.0.0.1:{cls.port}/mcp"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def _fetch(self, task, extra=None, mcp_url=None):
        argv = [
            "fetch", "--url", URL, "--task", task,
            "--tmp-root", str(self.root), "--mcp-url", mcp_url or self.mcp_url,
            "--token", "tok123", "--timeout-ms", "5000",
        ]
        if extra:
            argv.extend(extra)
        return _run_cli(argv)

    def test_01_direct_fetch_full_and_resume(self):
        rc, out, err = self._fetch("fixture-fetch", extra=["--expand-all"])
        self.assertEqual(rc, 0, err[:300])
        self.assertEqual(err, "")
        self.assertLess(len(out.encode("utf-8")), 1024)
        self.assertNotIn("<section", out)
        self.assertNotIn("const assetPathPrefix", out)
        summary = json.loads(out)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["task"], "fixture-fetch")
        self.assertEqual(summary["fileKey"], "FILEKEY")
        self.assertEqual(summary["rootNodeId"], ROOT_ID)
        self.assertEqual(summary["node"], "expand-all")
        self.assertEqual(summary["calls"], 24)
        self.assertEqual(summary["nodesFetched"], 23)
        self.assertTrue(summary["build"]["ok"])
        self.assertIn("stats", summary["build"])

        task_dir = self.root / "fixture-fetch"
        raw_files = sorted(p for p in (task_dir / "raw").iterdir() if p.is_file())
        self.assertEqual(len(raw_files), 24)
        self.assertTrue((raw_files[0]).name == "metadata.xml" or any(
            p.name == "metadata.xml" for p in raw_files))
        self.assertTrue((task_dir / "build" / "document.json").is_file())
        # Metadata saved as raw XML text, not JSON-encoded fixture wrapper.
        meta_text = (task_dir / "raw" / "metadata.xml").read_text(encoding="utf-8")
        self.assertEqual(meta_text, self.xml_text)
        manifest = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["transport"], "direct")
        self.assertEqual(manifest["node"], "expand-all")
        self.assertEqual(manifest["metadataFile"], "raw/metadata.xml")
        self.assertEqual(len(manifest["nodes"]), 23)
        self.assertEqual(manifest["nodes"][ROOT_ID]["kind"], "sparse")
        child_id = "34481:252504"
        self.assertEqual(manifest["nodes"][child_id]["kind"], "jsx")
        child_file = task_dir / manifest["nodes"][child_id]["file"]
        fixture_child = self.nodes[_safe(child_id)]
        self.assertEqual(
            hashlib.sha256(child_file.read_bytes()).hexdigest(),
            hashlib.sha256(fixture_child.encode("utf-8")).hexdigest(),
        )
        # Session protocol, auth header and Accept were used.
        self.assertIn("initialize", self.state.methods)
        self.assertIn("notifications/initialized", self.state.methods)
        self.assertEqual(len(self.state.notifications), 1)
        self.assertIn("Bearer tok123", self.state.auth_headers)
        self.assertTrue(any("text/event-stream" in (a or "") for a in self.state.accept_headers))
        self.assertGreater(self.state.sse_count, 0)
        calls_after_first = len(self.state.calls)
        self.assertEqual(calls_after_first, 24)

        # Second run: resume, no new MCP tool calls, still auto-builds.
        rc2, out2, err2 = self._fetch("fixture-fetch", extra=["--expand-all"])
        self.assertEqual(rc2, 0, err2[:300])
        self.assertEqual(err2, "")
        self.assertLess(len(out2.encode("utf-8")), 1024)
        summary2 = json.loads(out2)
        self.assertEqual(summary2["calls"], 0)
        self.assertEqual(summary2["nodesFetched"], 23)
        self.assertEqual(len(self.state.calls), calls_after_first)
        self.assertTrue(summary2["build"]["ok"])

    def test_02_max_nodes_cap(self):
        before = len(self.state.calls)
        rc, out, err = self._fetch(
            "capped-task", extra=["--expand-all", "--max-nodes", "3"],
        )
        self.assertEqual(rc, 0, err[:300])
        summary = json.loads(out)
        self.assertEqual(summary["nodesFetched"], 3)
        self.assertEqual(summary["calls"], 4)  # metadata + root + 2 children
        self.assertEqual(len(self.state.calls) - before, 4)

    def test_03_unreachable_port_compact_error(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()
        rc, out, err = self._fetch(
            "dead-task", mcp_url=f"http://127.0.0.1:{dead_port}/mcp",
            extra=["--timeout-ms", "1500"],
        )
        self.assertNotEqual(rc, 0)
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertNotIn("Traceback", err)
        self.assertLess(len(err.encode("utf-8")), 600)
        obj = json.loads(err.strip().splitlines()[-1])
        self.assertFalse(obj["ok"])
        self.assertIn("bridge", obj["hint"])
        self.assertIn("connection", obj["error"].lower())

    def test_04_direct_lazy_default_and_resume(self):
        before = len(self.state.calls)
        rc, out, err = self._fetch("lazy-task")
        self.assertEqual(rc, 0, err[:300])
        self.assertEqual(err, "")
        self.assertLess(len(out.encode("utf-8")), 1024)
        self.assertNotIn("<section", out)
        summary = json.loads(out)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["node"], "lazy")
        self.assertEqual(summary["calls"], 1)
        self.assertEqual(summary["nodesFetched"], 0)
        self.assertTrue(summary["build"]["ok"])
        stats = summary["build"]["stats"]
        self.assertGreater(stats["metaNodes"], 1)
        self.assertEqual(stats["jsxElements"], 0)

        task_dir = self.root / "lazy-task"
        raw_files = sorted(p.name for p in (task_dir / "raw").iterdir() if p.is_file())
        self.assertEqual(raw_files, ["metadata.xml"])
        manifest = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["node"], "lazy")
        self.assertEqual(manifest["nodes"], {})
        new_calls = self.state.calls[before:]
        self.assertEqual([c["name"] for c in new_calls], ["get_metadata"])
        self.assertTrue((task_dir / "build" / "document.json").is_file())

        # Lazy resume: nothing to do, 0 MCP calls, still builds.
        rc2, out2, err2 = self._fetch("lazy-task")
        self.assertEqual(rc2, 0, err2[:300])
        self.assertEqual(err2, "")
        summary2 = json.loads(out2)
        self.assertEqual(summary2["node"], "lazy")
        self.assertEqual(summary2["calls"], 0)
        self.assertEqual(summary2["nodesFetched"], 0)
        self.assertTrue(summary2["build"]["ok"])
        self.assertEqual(len(self.state.calls), before + 1)

    def _fetch_node(self, task, node_ids, extra=None, mcp_url=None):
        argv = [
            "fetch-node", task, *node_ids,
            "--tmp-root", str(self.root), "--mcp-url", mcp_url or self.mcp_url,
            "--token", "tok123", "--timeout-ms", "5000",
        ]
        if extra:
            argv.extend(extra)
        return _run_cli(argv)

    def test_05_fetch_node_selected_resume_force(self):
        rc, out, err = self._fetch("node-task")
        self.assertEqual(rc, 0, err[:300])
        self.assertEqual(json.loads(out)["calls"], 1)
        before = len(self.state.calls)

        # Hyphen form is normalized to API form.
        rc, out, err = self._fetch_node("node-task", ["34481-252504"])
        self.assertEqual(rc, 0, err[:300])
        self.assertEqual(err, "")
        self.assertLess(len(out.encode("utf-8")), 1024)
        self.assertNotIn("const assetPathPrefix", out)
        summary = json.loads(out)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["node"], "lazy")
        self.assertEqual(summary["calls"], 1)
        self.assertEqual(summary["nodesFetched"], 1)
        self.assertTrue(summary["build"]["ok"])
        self.assertEqual(self.state.calls[before]["name"], "get_design_context")
        self.assertEqual(self.state.calls[before]["args"]["nodeId"], "34481:252504")
        self.assertEqual(len(self.state.calls), before + 1)

        task_dir = self.root / "node-task"
        manifest = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
        self.assertIn("34481:252504", manifest["nodes"])
        self.assertEqual(manifest["nodes"]["34481:252504"]["kind"], "jsx")
        doc = json.loads((task_dir / "build" / "document.json").read_text(encoding="utf-8"))
        self.assertTrue(doc["nodes"]["34481:252504"]["hasJsx"])
        raw_files = sorted(p.name for p in (task_dir / "raw").iterdir() if p.is_file())
        self.assertEqual(
            raw_files,
            ["34481-252504.get_design_context.txt", "metadata.xml"],
        )

        # Repeat: already fetched => 0 calls, still builds.
        rc2, out2, err2 = self._fetch_node("node-task", ["34481:252504"])
        self.assertEqual(rc2, 0, err2[:300])
        self.assertEqual(err2, "")
        summary2 = json.loads(out2)
        self.assertEqual(summary2["calls"], 0)
        self.assertEqual(summary2["nodesFetched"], 1)
        self.assertTrue(summary2["build"]["ok"])
        self.assertEqual(len(self.state.calls), before + 1)

        # Multiple nodes in one request.
        rc3, out3, err3 = self._fetch_node(
            "node-task", ["34481:248329", "34481-248709"],
        )
        self.assertEqual(rc3, 0, err3[:300])
        summary3 = json.loads(out3)
        self.assertEqual(summary3["calls"], 2)
        self.assertEqual(summary3["nodesFetched"], 3)
        self.assertTrue(summary3["build"]["ok"])
        self.assertEqual(len(self.state.calls), before + 3)
        doc3 = json.loads((task_dir / "build" / "document.json").read_text(encoding="utf-8"))
        self.assertTrue(doc3["nodes"]["34481:248329"]["hasJsx"])
        self.assertTrue(doc3["nodes"]["34481:248709"]["hasJsx"])

        # --force refetches metadata and the requested node.
        before_force = len(self.state.calls)
        rc4, out4, err4 = self._fetch_node(
            "node-task", ["34481:252504"], extra=["--force"],
        )
        self.assertEqual(rc4, 0, err4[:300])
        summary4 = json.loads(out4)
        self.assertEqual(summary4["calls"], 2)
        self.assertEqual(
            [c["name"] for c in self.state.calls[before_force:]],
            ["get_metadata", "get_design_context"],
        )
        self.assertTrue(summary4["build"]["ok"])

    def test_06_fetch_node_preserves_instance_ids(self):
        rc, out, err = self._fetch("inst-task")
        self.assertEqual(rc, 0, err[:300])
        inst_id = "I34481:252504;27749:450020"
        safe = _safe(inst_id)
        jsx = [
            'export default function Inst() {\n  return (\n'
            f'    <div className="x" data-node-id="{inst_id}" data-name="Inst">\n'
            '      <p>hi</p>\n    </div>\n  );\n}\n'
        ]
        self.state.nodes[safe] = jsx
        try:
            rc, out, err = self._fetch_node("inst-task", [inst_id])
            self.assertEqual(rc, 0, err[:300])
            self.assertEqual(err, "")
            summary = json.loads(out)
            self.assertEqual(summary["calls"], 1)
            self.assertEqual(summary["nodesFetched"], 1)
            self.assertTrue(summary["build"]["ok"])
            self.assertEqual(self.state.calls[-1]["args"]["nodeId"], inst_id)
            task_dir = self.root / "inst-task"
            manifest = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
            self.assertIn(inst_id, manifest["nodes"])
            self.assertEqual(manifest["nodes"][inst_id]["file"], f"raw/{safe}.get_design_context.txt")
            doc = json.loads((task_dir / "build" / "document.json").read_text(encoding="utf-8"))
            self.assertTrue(doc["nodes"][inst_id]["hasJsx"])
        finally:
            self.state.nodes.pop(safe, None)

    def test_07_fetch_node_task_errors(self):
        # Missing task directory/manifest.
        rc, out, err = self._fetch_node("no-such-task", ["34481:252504"])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertLess(len(err.encode("utf-8")), 600)
        obj = json.loads(err.strip().splitlines()[-1])
        self.assertFalse(obj["ok"])
        self.assertIn("manifest", obj["error"].lower())

        # Invalid manifest missing fileKey.
        bad = self.root / "bad-manifest-task"
        (bad / "raw").mkdir(parents=True, exist_ok=True)
        (bad / "task.json").write_text(json.dumps({"rootNodeId": ROOT_ID}), encoding="utf-8")
        rc, out, err = self._fetch_node("bad-manifest-task", ["34481:252504"])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        obj = json.loads(err.strip().splitlines()[-1])
        self.assertFalse(obj["ok"])
        self.assertIn("fileKey", obj["error"])

    def test_08_reserve_batch_plan_semantics(self):
        task_dir = self.root / "plan-batch"
        url_info = {
            "url": URL, "fileKey": "FILEKEY", "nodeId": ROOT_ID,
            "taskName": "plan-batch",
        }
        plan = fetch_mod.FetchPlan(
            task_dir, url_info, transport="bridge",
            node_ids=["34481:252504", "34481:248329", "34481:248709"],
        )
        # metadata + 3 design contexts.
        self.assertEqual(plan.pending_count(), 4)
        current = plan.next_call()
        self.assertEqual(current["tool"], "get_metadata")

        batch = plan.reserve_batch(2)
        self.assertEqual(len(batch), 2)
        self.assertEqual(batch[0]["id"], current["id"])
        self.assertIsNone(plan.current)
        self.assertEqual(plan.pending_count(), 4)
        self.assertEqual(set(plan.reserved), {c["id"] for c in batch})

        # Returned calls are copies; lookup finds reserved calls.
        batch[0]["tool"] = "mutated"
        self.assertEqual(
            plan.find_call(current["id"])["tool"], "get_metadata",
        )
        queued = plan.queue[0]
        self.assertIs(plan.find_call(queued["id"]), queued)

        # Sequential /next does not return a reserved call again.
        nxt = plan.next_call()
        self.assertNotIn(nxt["id"], set(plan.reserved))
        self.assertEqual(plan.find_call(nxt["id"])["id"], nxt["id"])
        self.assertEqual(plan.pending_count(), 4)

        # Non-positive limits do not reserve or disturb current.
        self.assertEqual(plan.reserve_batch(0), [])
        self.assertIsNotNone(plan.current)
        self.assertEqual(plan.pending_count(), 4)

        # _take_call pops from reserved and decrements pending.
        taken = plan._take_call(current["id"])
        self.assertEqual(taken["id"], current["id"])
        self.assertIsNone(plan.find_call(current["id"]))
        self.assertEqual(plan.pending_count(), 3)

        # Ingesting a reserved call works as well.
        code_ing = plan.ingest(batch[1]["id"], "hello")
        self.assertTrue(code_ing["ok"])
        self.assertEqual(code_ing["pending"], 2)
        self.assertNotIn(batch[1]["id"], plan.reserved)


if __name__ == "__main__":
    unittest.main()

