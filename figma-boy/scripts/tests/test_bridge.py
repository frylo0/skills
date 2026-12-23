"""Tests for the local figma-boy bridge server (task 03)."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
OPENCODE_ROOT = SCRIPTS.parents[2]
FIXTURE = OPENCODE_ROOT / ".tmp" / "figma"
TMP_BASE = Path("/tmp/opencode/figma-boy-task03")
FIGMA_BOY = SCRIPTS / "figma_boy.py"
URL = "https://www.figma.com/design/FILEKEY/Bank?node-id=34481-253368"
ROOT_ID = "34481:253368"


def _safe(nid: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", nid)


def _load_fixture():
    xml_text = json.loads((FIXTURE / "res.json").read_text(encoding="utf-8"))
    nodes = {p.stem: p.read_text(encoding="utf-8")
             for p in (FIXTURE / "nodes").glob("*.txt")}
    return xml_text, nodes


def _http(method, url, body=None, raw=None):
    data = raw if raw is not None else (
        json.dumps(body).encode("utf-8") if body is not None else None
    )
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            txt = resp.read().decode("utf-8")
            return resp.status, json.loads(txt) if txt else None
    except urllib.error.HTTPError as exc:
        txt = exc.read().decode("utf-8")
        return exc.code, json.loads(txt) if txt else None


class BridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (FIXTURE / "res.json").is_file():
            raise unittest.SkipTest("fixture not available")
        TMP_BASE.mkdir(parents=True, exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=str(TMP_BASE))
        cls.root = Path(cls.tmp.name)
        cls.xml_text, cls.nodes = _load_fixture()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _start_bridge(self, task, extra=None):
        argv = [
            sys.executable, str(FIGMA_BOY), "bridge", "--url", URL,
            "--task", task, "--tmp-root", str(self.root),
            "--port", "0", "--max-nodes", "100",
        ]
        if extra:
            argv.extend(extra)
        proc = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1,
        )
        line = proc.stdout.readline()
        if not line:
            out, err = proc.communicate(timeout=5)
            self.fail(f"bridge did not start: rc={proc.returncode} err={err[:300]}")
        info = json.loads(line)
        self.assertTrue(info.get("ok"))
        self.assertEqual(info.get("task"), task)
        self.assertTrue(info.get("listening", "").startswith("http://127.0.0.1:"))
        return proc, info

    def _fixture_text_for_call(self, call):
        tool = call["tool"]
        node_id = call["args"].get("nodeId")
        if tool == "get_metadata":
            return self.xml_text
        if tool == "get_design_context" and node_id == ROOT_ID:
            return self.xml_text
        return self.nodes.get(_safe(node_id or "")) or ""

    def _wrap_result(self, idx, text):
        if idx % 3 == 0:
            return {"content": [{"type": "text", "text": text}]}
        if idx % 3 == 1:
            return {"output": text}
        return text

    def _pump_all(self, base, limit=50):
        calls = []
        while True:
            code, nxt = _http("GET", base + "/next")
            self.assertEqual(code, 200)
            if nxt.get("done"):
                self.assertEqual(nxt.get("pending"), 0)
                break
            cur = nxt["call"]
            calls.append(cur)
            text = self._fixture_text_for_call(cur)
            self.assertTrue(text)
            result = self._wrap_result(len(calls) - 1, text)
            code, ing = _http("POST", base + "/ingest", {
                "id": cur["id"], "tool": cur["tool"], "result": result,
            })
            self.assertEqual(code, 200, str(ing)[:200])
            self.assertTrue(ing["ok"])
            if len(calls) > limit:
                self.fail("bridge queue did not finish")
        return calls

    def test_01_bridge_pump_summary_outline_shutdown(self):
        task = "bridge-task"
        proc, info = self._start_bridge(
            task, extra=["--expand-all", "--idle-timeout", "60"],
        )
        base = info["listening"]
        try:
            # Validation errors are JSON 400 and don't break the server.
            code, nxt = _http("GET", base + "/next")
            self.assertEqual(code, 200)
            self.assertFalse(nxt["done"])
            call = nxt["call"]
            self.assertEqual(call["tool"], "get_metadata")
            self.assertEqual(call["args"]["nodeId"], ROOT_ID)
            self.assertEqual(call["args"]["fileKey"], "FILEKEY")
            self.assertEqual(call["saveAs"], "raw/metadata.xml")
            self.assertNotIn("excludeScreenshot", call["args"])

            bad_code, bad = _http("POST", base + "/ingest", {
                "id": "nope", "tool": "get_metadata", "result": "x",
            })
            self.assertEqual(bad_code, 400)
            self.assertFalse(bad["ok"])
            bad_code2, bad2 = _http("POST", base + "/ingest", {
                "id": call["id"], "tool": "get_design_context", "result": "x",
            })
            self.assertEqual(bad_code2, 400)
            self.assertFalse(bad2["ok"])
            bad_code3, bad3 = _http("POST", base + "/ingest", raw=b"not json")
            self.assertEqual(bad_code3, 400)
            self.assertFalse(bad3["ok"])

            calls = 0
            first_call = call
            fixture_hashes = {}
            while True:
                if calls == 0:
                    cur = first_call
                else:
                    code, nxt = _http("GET", base + "/next")
                    self.assertEqual(code, 200)
                    if nxt.get("done"):
                        self.assertEqual(nxt.get("pending"), 0)
                        break
                    cur = nxt["call"]
                self.assertIn("id", cur)
                self.assertIn("saveAs", cur)
                if cur["tool"] == "get_design_context":
                    self.assertEqual(cur["args"]["fileKey"], "FILEKEY")
                    self.assertTrue(cur["args"]["excludeScreenshot"])
                    self.assertEqual(cur["args"]["skillNames"], "figma-design-to-code")
                    self.assertTrue(cur["saveAs"].startswith("raw/"))
                    self.assertTrue(cur["saveAs"].endswith(".get_design_context.txt"))
                text = self._fixture_text_for_call(cur)
                self.assertTrue(text)
                fixture_hashes[cur["saveAs"]] = hashlib.sha256(
                    text.encode("utf-8")).hexdigest()
                result = self._wrap_result(calls, text)
                code, ing = _http("POST", base + "/ingest", {
                    "id": cur["id"], "tool": cur["tool"], "result": result,
                })
                self.assertEqual(code, 200, str(ing)[:200])
                self.assertTrue(ing["ok"])
                self.assertEqual(ing["id"], cur["id"])
                self.assertEqual(ing["saved"], cur["saveAs"])
                self.assertEqual(ing["bytes"], len(text.encode("utf-8")))
                calls += 1
                if calls > 50:
                    self.fail("bridge queue did not finish")
                if calls == 1:
                    # One-at-a-time: repeated /next before ingest is same call.
                    pass
            self.assertEqual(calls, 24)

            code, summary = _http("GET", base + "/summary")
            self.assertEqual(code, 200)
            self.assertTrue(summary["ok"])
            self.assertTrue(summary["done"])
            self.assertEqual(summary["pending"], 0)
            self.assertEqual(summary["task"], task)
            self.assertEqual(summary["nodesFetched"], 23)
            self.assertTrue(summary["build"]["ok"])
            self.assertLess(len(json.dumps(summary).encode("utf-8")), 1024)

            task_dir = self.root / task
            raw_files = sorted(p for p in (task_dir / "raw").iterdir() if p.is_file())
            self.assertEqual(len(raw_files), 24)
            self.assertTrue((task_dir / "build" / "document.json").is_file())
            manifest = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["transport"], "bridge")
            self.assertEqual(manifest["node"], "expand-all")
            self.assertEqual(len(manifest["nodes"]), 23)
            # Verify saved file content integrity for a JSX child and metadata.
            for rel, h in fixture_hashes.items():
                got = hashlib.sha256((task_dir / rel).read_bytes()).hexdigest()
                self.assertEqual(got, h, rel)

            # GET /next after completion reports done.
            code, done = _http("GET", base + "/next")
            self.assertEqual((code, done), (200, {"done": True, "pending": 0}))

            # Query CLI works on the bridge-produced task.
            res = subprocess.run(
                [sys.executable, str(FIGMA_BOY), "outline", task,
                 "--tmp-root", str(self.root)],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr[:200])
            self.assertLess(len(res.stdout), 5000)
            self.assertIn("# outline 34481:253368", res.stdout)
            self.assertIn("34481:252504", res.stdout)

            code, shut = _http("POST", base + "/shutdown", {})
            self.assertEqual(code, 200)
            self.assertEqual(shut, {"ok": True})
            rest_out, rest_err = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, rest_err[:200])
            self.assertEqual(rest_out.strip(), "")
            self.assertEqual(rest_err, "")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_02_bridge_lazy_metadata_only(self):
        task = "bridge-lazy"
        proc, info = self._start_bridge(task, extra=["--idle-timeout", "60"])
        self.assertEqual(info.get("node"), "lazy")
        base = info["listening"]
        try:
            calls = self._pump_all(base)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["tool"], "get_metadata")
            self.assertEqual(calls[0]["saveAs"], "raw/metadata.xml")

            code, summary = _http("GET", base + "/summary")
            self.assertEqual(code, 200)
            self.assertTrue(summary["ok"])
            self.assertTrue(summary["done"])
            self.assertEqual(summary["pending"], 0)
            self.assertEqual(summary["node"], "lazy")
            self.assertEqual(summary["calls"], 1)
            self.assertEqual(summary["nodesFetched"], 0)
            self.assertTrue(summary["build"]["ok"])
            self.assertGreater(summary["build"]["stats"]["metaNodes"], 1)
            self.assertEqual(summary["build"]["stats"]["jsxElements"], 0)
            self.assertLess(len(json.dumps(summary).encode("utf-8")), 1024)

            task_dir = self.root / task
            raw_files = sorted(p.name for p in (task_dir / "raw").iterdir() if p.is_file())
            self.assertEqual(raw_files, ["metadata.xml"])
            manifest = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["node"], "lazy")
            self.assertEqual(manifest["nodes"], {})

            # outline works on metadata-only build.
            res = subprocess.run(
                [sys.executable, str(FIGMA_BOY), "outline", task,
                 "--tmp-root", str(self.root)],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr[:200])
            self.assertIn("# outline 34481:253368", res.stdout)
            self.assertIn("34481:252504", res.stdout)

            code, _shut = _http("POST", base + "/shutdown", {})
            self.assertEqual(code, 200)
            out, err = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, err[:200])
            self.assertEqual(out.strip(), "")
            self.assertEqual(err, "")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_03_bridge_node_id_sparse_no_expansion(self):
        task = "bridge-node-root"
        proc, info = self._start_bridge(
            task,
            extra=["--node-id", "34481-253368", "--idle-timeout", "60"],
        )
        base = info["listening"]
        try:
            calls = self._pump_all(base)
            self.assertEqual([c["tool"] for c in calls],
                             ["get_metadata", "get_design_context"])
            self.assertEqual(calls[1]["args"]["nodeId"], ROOT_ID)

            code, summary = _http("GET", base + "/summary")
            self.assertEqual(code, 200)
            self.assertTrue(summary["ok"])
            self.assertTrue(summary["done"])
            self.assertEqual(summary["node"], "lazy")
            # Root design context is sparse XML; lazy node must not expand it.
            self.assertEqual(summary["calls"], 2)
            self.assertEqual(summary["nodesFetched"], 1)
            self.assertTrue(summary["build"]["ok"])

            task_dir = self.root / task
            raw_files = sorted(p.name for p in (task_dir / "raw").iterdir() if p.is_file())
            self.assertEqual(
                raw_files,
                ["34481-253368.get_design_context.txt", "metadata.xml"],
            )
            manifest = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
            self.assertEqual(list(manifest["nodes"]), [ROOT_ID])
            self.assertEqual(manifest["nodes"][ROOT_ID]["kind"], "sparse")

            code, _shut = _http("POST", base + "/shutdown", {})
            self.assertEqual(code, 200)
            proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_04_bridge_node_ids_repeatable_and_resume(self):
        task = "bridge-node-multi"
        proc, info = self._start_bridge(
            task,
            extra=[
                "--node-id", "34481-252504",
                "--node-id", "34481:248329",
                "--idle-timeout", "60",
            ],
        )
        base = info["listening"]
        try:
            calls = self._pump_all(base)
            self.assertEqual([c["tool"] for c in calls], [
                "get_metadata", "get_design_context", "get_design_context",
            ])
            self.assertEqual([c["args"]["nodeId"] for c in calls[1:]],
                             ["34481:252504", "34481:248329"])
            code, summary = _http("GET", base + "/summary")
            self.assertEqual(code, 200)
            self.assertTrue(summary["ok"])
            self.assertTrue(summary["done"])
            self.assertEqual(summary["calls"], 3)
            self.assertEqual(summary["nodesFetched"], 2)
            self.assertTrue(summary["build"]["ok"])
            code, _shut = _http("POST", base + "/shutdown", {})
            self.assertEqual(code, 200)
            proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

        # Resume: already fetched node + existing metadata => 0 calls.
        proc, info = self._start_bridge(
            task,
            extra=["--node-id", "34481:252504", "--idle-timeout", "60"],
        )
        base = info["listening"]
        try:
            calls = self._pump_all(base)
            self.assertEqual(calls, [])
            code, summary = _http("GET", base + "/summary")
            self.assertEqual(code, 200)
            self.assertEqual(summary["calls"], 0)
            self.assertEqual(summary["nodesFetched"], 2)
            self.assertTrue(summary["build"]["ok"])
            code, _shut = _http("POST", base + "/shutdown", {})
            self.assertEqual(code, 200)
            proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

        # Resume with a new node: metadata skipped, only that node queued.
        proc, info = self._start_bridge(
            task,
            extra=["--node-id", "34481-248709", "--idle-timeout", "60"],
        )
        base = info["listening"]
        try:
            calls = self._pump_all(base)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["tool"], "get_design_context")
            self.assertEqual(calls[0]["args"]["nodeId"], "34481:248709")
            code, summary = _http("GET", base + "/summary")
            self.assertEqual(code, 200)
            self.assertEqual(summary["calls"], 1)
            self.assertEqual(summary["nodesFetched"], 3)
            self.assertTrue(summary["build"]["ok"])
            code, _shut = _http("POST", base + "/shutdown", {})
            self.assertEqual(code, 200)
            proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_06_batch_pump_out_of_order_and_limits(self):
        task = "bridge-batch"
        node_ids = [
            "34481:252504", "34481:248329", "34481:248709",
            "34481:249887", "34481:250677", "34481:251575",
            "34481:252282", "34578:351722", "34944:470352",
            "35014:458914", "35014:458931", "35014:459575",
        ]
        extra = ["--idle-timeout", "60"]
        for nid in node_ids:
            extra.extend(["--node-id", nid])
        proc, info = self._start_bridge(task, extra=extra)
        base = info["listening"]
        try:
            # Default limit is 4; all pending calls (metadata + 12 nodes = 13).
            code, batch1 = _http("GET", base + "/next-batch")
            self.assertEqual(code, 200)
            self.assertEqual(set(batch1), {"done", "pending", "calls"})
            self.assertFalse(batch1["done"])
            self.assertEqual(batch1["pending"], 13)
            self.assertEqual(len(batch1["calls"]), 4)
            self.assertEqual(batch1["calls"][0]["tool"], "get_metadata")
            self.assertEqual(batch1["calls"][0]["saveAs"], "raw/metadata.xml")

            # limit is clamped to 1..8.
            code, batch2 = _http("GET", base + "/next-batch?limit=0")
            self.assertEqual(code, 200)
            self.assertEqual(len(batch2["calls"]), 1)
            self.assertFalse(batch2["done"])
            self.assertEqual(batch2["pending"], 13)

            code, batch3 = _http("GET", base + "/next-batch?limit=999")
            self.assertEqual(code, 200)
            self.assertEqual(len(batch3["calls"]), 8)
            self.assertFalse(batch3["done"])
            self.assertEqual(batch3["pending"], 13)

            all_calls = batch1["calls"] + batch2["calls"] + batch3["calls"]
            self.assertEqual(len(all_calls), 13)
            self.assertEqual(len({c["id"] for c in all_calls}), 13)
            self.assertEqual(
                {c["args"]["nodeId"] for c in all_calls[1:]},
                set(node_ids),
            )

            # All calls are reserved; queue is empty but not done.
            code, empty = _http("GET", base + "/next-batch")
            self.assertEqual(code, 200)
            self.assertEqual(empty, {"done": False, "pending": 13, "calls": []})
            code, summary_wait = _http("GET", base + "/summary")
            self.assertEqual(code, 200)
            self.assertFalse(summary_wait["done"])
            self.assertEqual(summary_wait["pending"], 13)
            self.assertIsNone(summary_wait["build"])

            # Reserved ids are known to /ingest and tool mismatches are caught.
            reserved = batch1["calls"][1]
            wrong_tool = (
                "get_metadata"
                if reserved["tool"] != "get_metadata"
                else "get_design_context"
            )
            bad_code, bad = _http("POST", base + "/ingest", {
                "id": reserved["id"], "tool": wrong_tool, "result": "x",
            })
            self.assertEqual(bad_code, 400)
            self.assertFalse(bad["ok"])
            self.assertIn("tool mismatch", bad["error"])

            texts = {}
            fixture_hashes = {}
            for cur in all_calls:
                text = self._fixture_text_for_call(cur)
                self.assertTrue(text)
                texts[cur["id"]] = text
                fixture_hashes[cur["saveAs"]] = hashlib.sha256(
                    text.encode("utf-8")).hexdigest()

            # Ingest the first batch in reverse order.
            expected_pending = 13
            for idx, cur in enumerate(reversed(batch1["calls"])):
                result = self._wrap_result(idx, texts[cur["id"]])
                code, ing = _http("POST", base + "/ingest", {
                    "id": cur["id"], "tool": cur["tool"], "result": result,
                })
                self.assertEqual(code, 200, str(ing)[:200])
                self.assertTrue(ing["ok"])
                self.assertEqual(ing["saved"], cur["saveAs"])
                expected_pending -= 1
                self.assertEqual(ing["pending"], expected_pending)

            # Reserved calls remain pending, so done is still false.
            code, waiting = _http("GET", base + "/next-batch")
            self.assertEqual(code, 200)
            self.assertEqual(waiting, {"done": False, "pending": 9, "calls": []})

            # Ingest the rest out of order as well.
            for idx, cur in enumerate(reversed(all_calls[4:])):
                result = self._wrap_result(idx, texts[cur["id"]])
                code, ing = _http("POST", base + "/ingest", {
                    "id": cur["id"], "tool": cur["tool"], "result": result,
                })
                self.assertEqual(code, 200, str(ing)[:200])
                self.assertTrue(ing["ok"])

            code, done = _http("GET", base + "/next-batch")
            self.assertEqual(code, 200)
            self.assertEqual(done, {"done": True, "pending": 0, "calls": []})

            code, summary = _http("GET", base + "/summary")
            self.assertEqual(code, 200)
            self.assertTrue(summary["ok"])
            self.assertTrue(summary["done"])
            self.assertEqual(summary["pending"], 0)
            self.assertEqual(summary["node"], "lazy")
            self.assertEqual(summary["calls"], 13)
            self.assertEqual(summary["nodesFetched"], 12)
            self.assertTrue(summary["build"]["ok"])

            task_dir = self.root / task
            raw_files = sorted(p.name for p in (task_dir / "raw").iterdir() if p.is_file())
            self.assertEqual(len(raw_files), 13)
            self.assertIn("metadata.xml", raw_files)
            for rel, h in fixture_hashes.items():
                got = hashlib.sha256((task_dir / rel).read_bytes()).hexdigest()
                self.assertEqual(got, h, rel)
            manifest = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["node"], "lazy")
            self.assertEqual(len(manifest["nodes"]), 12)

            code, _shut = _http("POST", base + "/shutdown", {})
            self.assertEqual(code, 200)
            out, err = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, err[:200])
            self.assertEqual(out.strip(), "")
            self.assertEqual(err, "")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_05_idle_timeout_auto_shutdown(self):
        proc, info = self._start_bridge("idle-task", extra=["--idle-timeout", "1"])
        try:
            # No requests after startup; server should stop by itself.
            out, err = proc.communicate(timeout=8)
            self.assertEqual(proc.returncode, 0, err[:200])
            self.assertEqual(out.strip(), "")
            self.assertEqual(err, "")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


if __name__ == "__main__":
    unittest.main()

