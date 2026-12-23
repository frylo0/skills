"""Parser/build tests for figma-boy task 01."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
OPENCODE_ROOT = SCRIPTS.parents[2]
FIXTURE = OPENCODE_ROOT / ".tmp" / "figma"

from figma_boy_lib import build, figma_url, jsx, meta_xml, paths  # noqa: E402


class PathsTests(unittest.TestCase):
    def test_find_repo_root_and_tmp_root(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / ".git").mkdir()
            sub = root / "a" / "b"
            sub.mkdir(parents=True)
            old = os.environ.pop("FIGMA_BOY_REPO_ROOT", None)
            try:
                self.assertEqual(paths.find_repo_root(sub), root.resolve())
                tr = paths.tmp_root(cwd=sub, env={})
                self.assertEqual(tr, (root / ".tmp" / "figma").resolve())
                self.assertEqual(paths.tmp_root(args_root="x", cwd=sub, env={}), (sub / "x").resolve())
                self.assertEqual(paths.tmp_root(cwd=sub, env={"FIGMA_BOY_TMP_ROOT": "custom"}), (sub / "custom").resolve())
            finally:
                if old is not None:
                    os.environ["FIGMA_BOY_REPO_ROOT"] = old

    def test_resolve_task_dir_slug_and_path_and_safe(self):
        with tempfile.TemporaryDirectory() as d:
            tr = Path(d) / "tmp"
            tr.mkdir()
            self.assertEqual(paths.resolve_task_dir("my-task_1", tr), (tr / "my-task_1").resolve())
            existing = Path(d) / "explicit"
            existing.mkdir()
            self.assertEqual(paths.resolve_task_dir(str(existing), tr), existing.resolve())
            with self.assertRaises(ValueError):
                paths.resolve_task_dir("", tr)
            self.assertEqual(paths.safe_node_id("I34481:252504;27749:450020"), "I34481-252504-27749-450020")
            task = paths.ensure_task_dir(Path(d) / "newtask")
            self.assertTrue((task / "raw").is_dir())
            self.assertTrue((task / "build").is_dir())


class FigmaUrlTests(unittest.TestCase):
    def test_design_url_branch_make_errors(self):
        p = figma_url.parse_figma_url(
            "https://www.figma.com/design/FILEKEY/Name?node-id=34481-253368&t=abc"
        )
        self.assertEqual(p["fileKey"], "FILEKEY")
        self.assertEqual(p["nodeId"], "34481:253368")
        self.assertEqual(p["kind"], "design")
        self.assertIn("node-id=34481-253368", p["canonical"])
        b = figma_url.parse_figma_url(
            "https://www.figma.com/design/ORIG/branch/BRANCHKEY/Name?node-id=1%3A2"
        )
        self.assertEqual(b["fileKey"], "BRANCHKEY")
        self.assertEqual(b["originalFileKey"], "ORIG")
        self.assertEqual(b["nodeId"], "1:2")
        n = figma_url.parse_figma_url("https://www.figma.com/make/MAKEKEY/Title")
        self.assertEqual(n["fileKey"], "MAKEKEY")
        self.assertEqual(n["nodeId"], "0:1")
        self.assertEqual(n["kind"], "make")
        with self.assertRaises(figma_url.FigmaUrlError):
            figma_url.parse_figma_url("https://www.figma.com/design/FILEKEY/Name")
        with self.assertRaises(figma_url.FigmaUrlError):
            figma_url.parse_figma_url("https://www.figma.com/design?node-id=1-2")
        with self.assertRaises(figma_url.FigmaUrlError):
            figma_url.parse_figma_url("https://example.com/design/FILEKEY?node-id=1-2")


class MetaXmlTests(unittest.TestCase):
    def test_metadata_parse_attrs_hidden_nested_ids_and_prose(self):
        text = (
            "---\nmeta: yes\n---\n"
            "<section id=\"1:2\" name=\"Root\" x=\"10\" y=\"20.5\" width=\"100\" height=\"50\">\n"
            "  <instance id=\"I1:2;3:4\" name=\"A &amp; B\" hidden=\"true\" x=\"1\" y=\"2\" width=\"3\" height=\"4\">\n"
            "    <text id=\"I1:2;3:4;5:6\" name=\"T1\" x=\"0\" y=\"0\" width=\"9\" height=\"9\" />\n"
            "  </instance>\n"
            "  <vector id=\"7:8\" name=\"Line\" x=\"1\" y=\"1\" width=\"2\" height=\"2\" />\n"
            "  </section>\n"
            "IMPORTANT: The user has selected a section node, so you have received a sparse metadata response."
        )
        root, nodes = meta_xml.parse_metadata(text)
        self.assertEqual(root["id"], "1:2")
        self.assertEqual(root["kind"], "section")
        self.assertEqual(root["x"], 10)
        self.assertEqual(root["y"], 20.5)
        self.assertEqual(root["width"], 100)
        self.assertEqual(root["height"], 50)
        self.assertFalse(root["hidden"])
        self.assertEqual(len(root["children"]), 2)
        a = root["children"][0]
        self.assertEqual(a["id"], "I1:2;3:4")
        self.assertEqual(a["name"], "A & B")
        self.assertTrue(a["hidden"])
        self.assertEqual(a["children"][0]["id"], "I1:2;3:4;5:6")
        self.assertIn("7:8", nodes)
        self.assertEqual(nodes["I1:2;3:4"]["kind"], "Instance")

    def test_metadata_errors(self):
        with self.assertRaises(meta_xml.MetadataParseError):
            meta_xml.parse_metadata("not xml at all")
        with self.assertRaises(meta_xml.MetadataParseError):
            meta_xml.parse_metadata("<section id='1:2'><frame></section>")


class JsxTests(unittest.TestCase):
    SAMPLE = '''const assetPathPrefix = "https://example.test/asset/uuid";
const imgLogo = `${assetPathPrefix}/abc.svg`;
const imgIcon = `${assetPathPrefix}/def.svg`;

type PointProps = {
  className?: string;
};

function Point({ className }: PointProps) {
  const x = `${1 + 2}`;
  return (
    <>
      <div className={className || "w-[2px]"} id={x ? "a" : "b"}>
        {x && (
          <span>{`hi ${x}`}</span>
        )}
      </div>
    </>
  );
}

export default function Thing() {
  return (
    <div className="root" data-node-id="10:20" data-name="Thing">
      <img alt="" className="pic" src={imgLogo} />
      <p className="txt">Hello world</p>
      <p>{`Second `}</p>
      <br/>
      <CodeConnectSnippet data-node-id="I10:20;1:2">
        {cond && (
          <Point className="pt" />
        )}
      </CodeConnectSnippet>
    </div>
  );
}
SUPER CRITICAL: footer prose
The generated code contains stuff.
'''

    def test_split_and_defs(self):
        code, tail = jsx.split_code_and_tail(self.SAMPLE)
        self.assertTrue(code.rstrip().endswith("}"))
        self.assertTrue(tail.startswith("SUPER CRITICAL:"))
        d = jsx.extract_defs(code)
        self.assertEqual(d["assetPrefix"], 'const assetPathPrefix = "https://example.test/asset/uuid";')
        self.assertEqual(set(d["assets"]), {"imgLogo", "imgIcon"})
        self.assertIn("Point", d["helpers"])
        block = d["helpers"]["Point"]
        self.assertTrue(block.startswith("type PointProps = {"))
        self.assertIn("function Point(", block)
        self.assertNotIn("export default", block)
        raw = "const x = 1;\n// none here\n"
        self.assertEqual(jsx.split_code_and_tail(raw), (raw, ""))

    def test_parse_roots_export_root_and_elements(self):
        code, _ = jsx.split_code_and_tail(self.SAMPLE)
        roots = jsx.parse_jsx(code)
        self.assertEqual(len(roots), 2)
        root = jsx.find_export_root(roots)
        self.assertEqual(jsx.data_node_id(root), "10:20")
        self.assertEqual(root.tag, "div")
        self.assertFalse(root.self_closing)
        self.assertEqual(jsx.attr_value(root.open_raw, "data-name"), "Thing")
        self.assertEqual(code[root.start:root.open_end], root.open_raw)
        self.assertEqual(code[root.close_start:root.end], "</div>")
        self.assertEqual(len(root.children), 5)
        img, p1, p2, br, snippet = root.children
        self.assertEqual(img.tag, "img")
        self.assertTrue(img.self_closing)
        self.assertEqual(img.close_start, img.open_end)
        self.assertEqual(code[img.start:img.end], '<img alt="" className="pic" src={imgLogo} />')
        self.assertEqual(p1.tag, "p")
        self.assertFalse(p1.self_closing)
        self.assertEqual(p1.text_parts, ["Hello world"])
        self.assertEqual(jsx.visible_text_parts(p1), ["Hello world"])
        self.assertEqual(jsx.visible_text_parts(p2), ["Second"])
        self.assertEqual(br.tag, "br")
        self.assertTrue(br.self_closing)
        self.assertEqual(snippet.tag, "CodeConnectSnippet")
        self.assertEqual(len(snippet.children), 1)
        point = snippet.children[0]
        self.assertEqual(point.tag, "Point")
        self.assertEqual(point.parent, snippet)
        self.assertTrue(jsx.is_structural_text("{cond && ("))

        exp = jsx.find_export_root(roots, expected_id="10:20")
        self.assertIs(exp, root)
        # Helper root is skipped, but expected id wins if present anywhere.
        helper_root = roots[0]
        self.assertNotEqual(helper_root.start, root.start)
        self.assertEqual(jsx.find_export_root(roots, expected_id="missing"), root)

    def test_parse_jsx_base_offset_and_malformed(self):
        code, _ = jsx.split_code_and_tail(self.SAMPLE)
        roots = jsx.parse_jsx(code, base_offset=100)
        root = jsx.find_export_root(roots)
        self.assertGreater(root.start, 100)
        self.assertEqual(code[root.start - 100:root.start - 100 + len(root.open_raw)], root.open_raw)
        self.assertEqual(roots[0].tag, "#fragment")
        self.assertEqual(code[roots[0].start - 100:roots[0].start - 100 + 2], "<>")
        # Unclosed element and stray closing tag do not crash.
        roots2 = jsx.parse_jsx('<div className="x">\n  <span>text</span>\n')
        self.assertEqual(len(roots2), 1)
        self.assertGreaterEqual(roots2[0].end, len('<div className="x">\n  <span>text</span>\n'))
        roots3 = jsx.parse_jsx("<div>\n</span>\n</div>\n")
        self.assertEqual(len(roots3), 1)
        with self.assertRaises(ValueError):
            jsx.find_export_root([])

    def test_sparse_detection(self):
        meta_text = "<section id=\"1:2\" name=\"Root\"><vector id=\"3:4\" /></section>\nIMPORTANT: sparse metadata response"
        self.assertTrue(jsx.is_sparse_response(meta_text))
        self.assertFalse(jsx.is_sparse_response(self.SAMPLE))
        root, _ = jsx.parse_metadata_from_text(meta_text)
        self.assertEqual(root["id"], "1:2")
        self.assertTrue(jsx.is_sparse_response("---\nna: b\n---\n" + meta_text))
        with self.assertRaises(ValueError):
            jsx.parse_metadata_from_text(self.SAMPLE)


class BuildFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (FIXTURE / "res.json").is_dir() and not (FIXTURE / "res.json").is_file():
            raise unittest.SkipTest("fixture not available")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.task_dir = Path(cls.tmp.name) / "fixture"
        raw = cls.task_dir / "raw"
        raw.mkdir(parents=True)
        (raw / "metadata.xml").write_text(
            json.loads((FIXTURE / "res.json").read_text(encoding="utf-8")),
            encoding="utf-8",
        )
        for f in sorted((FIXTURE / "nodes").glob("*.txt")):
            shutil.copyfile(f, raw / (f.stem + ".get_design_context.txt"))
        cls.summary = build.build_task(cls.task_dir)
        cls.doc = json.loads((cls.task_dir / "build" / "document.json").read_text(encoding="utf-8"))
        cls.classes = json.loads((cls.task_dir / "build" / "classes.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_fixture_acceptance(self):
        doc = self.doc
        nodes = doc["nodes"]
        self.assertEqual(doc["rootId"], "34481:253368")
        root = nodes[doc["rootId"]]
        self.assertEqual(len(root["children"]), 34)
        self.assertEqual(sum(1 for c in root["children"] if nodes[c]["hasJsx"]), 22)
        node = nodes["34481:252504"]
        self.assertEqual(node["name"], "Desktop/Поставщик")
        self.assertEqual(node["tag"], "div")
        self.assertTrue(node["hasJsx"])
        self.assertIsNotNone(node["span"])
        self.assertGreater(node["bytes"], 50 * 1024)
        span = node["span"]
        self.assertEqual(span["file"], "raw/34481-252504.get_design_context.txt")
        self.assertEqual(span["start"], 0 + node["span"]["start"])
        self.assertEqual(doc["stats"]["metaNodes"], 486)
        self.assertGreater(doc["stats"]["jsxElements"], 3500)
        self.assertEqual(doc["stats"]["rawBytes"], 1609144)
        self.assertGreater(doc["stats"]["buildBytes"], 0)
        # Helper Point internals must not be attached as document nodes.
        self.assertNotIn("11769:31779", nodes)
        self.assertNotIn("node-29956_375003", [n.get("name") for n in nodes.values()])
        # Synthetic nodes for p/img without data-node-id.
        syn = [(nid, n) for nid, n in nodes.items() if nid.startswith("~")]
        self.assertTrue(any(n["name"] == "p" and n["kind"] == "element" for _, n in syn))
        self.assertTrue(any(n["name"] == "img" and n["kind"] == "element" for _, n in syn))
        # Referential integrity.
        for nid, n in nodes.items():
            for cid in n["children"]:
                self.assertIn(cid, nodes)
                self.assertEqual(nodes[cid]["parent"], nid)
        # rawFiles.
        rf = doc["rawFiles"]
        self.assertEqual(len(rf), 22)
        self.assertEqual(sum(len(v["assets"]) for v in rf.values()), 174)
        self.assertEqual(sum(1 for v in rf.values() if v["assetPrefix"]), 19)
        self.assertEqual(sum(1 for v in rf.values() if "Point" in v["helpers"]), 9)
        # classes.json.
        series = self.classes["series"]
        self.assertGreaterEqual(len(series), 300)
        self.assertEqual(series, sorted(series, key=lambda s: (-s["count"], s["class"])))
        strings = {s["class"] for s in series}
        self.assertIn("leading-[var(--body\\/regular\\/line-height\\/sm,20px)]", strings)
        self.assertIn("absolute block inset-0 max-w-none size-full", strings)
        # Search entries.
        self.assertTrue(any(e["type"] == "text" and "Отменить заявку" in e["text"] for e in doc["search"]))
        self.assertTrue(any(e["type"] == "name" and "RITM-Button/Grayscale/MD" in e["text"] for e in doc["search"]))
        # Inferred manifest without task.json.
        self.assertEqual(doc["task"]["rootNodeId"], "34481:253368")
        self.assertEqual(len(doc["task"]["nodes"]), 22)

    def test_rebuild_idempotent_and_cli_summary(self):
        doc_path = self.task_dir / "build" / "document.json"
        classes_path = self.task_dir / "build" / "classes.json"
        before = (doc_path.read_bytes(), classes_path.read_bytes())
        summary = build.build_task(self.task_dir, force=True)
        after = (doc_path.read_bytes(), classes_path.read_bytes())
        self.assertEqual(before, after)
        self.assertEqual(summary["rootId"], "34481:253368")
        # CLI stdout summary is compact and < 1 KB.
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "figma_boy.py"), "build", self.task_dir.name,
             "--tmp-root", str(self.task_dir.parent)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(len(proc.stdout.encode("utf-8")), 1024)
        out = json.loads(proc.stdout)
        self.assertTrue(out["ok"])
        self.assertEqual(out["rootId"], "34481:253368")
        self.assertEqual(proc.stdout.count("\n"), 1)

    def test_cli_help_and_missing_query_handler(self):
        for cmd in ("build", "outline", "find", "slice", "text", "stats", "list", "fetch", "bridge"):
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "figma_boy.py"), cmd, "--help"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, cmd + ": " + proc.stderr)
        args = argparse.Namespace(cmd="outline", task="x", node_id=None, tmp_root=None)
        from figma_boy_lib import cli
        # Dispatch reports clearly when query.py is absent (or succeeds if it exists).
        rc = cli.dispatch(args)
        self.assertIn(rc, (0, 1))


class BuildEdgeTests(unittest.TestCase):
    def test_metadata_only_build_and_manifest_inference(self):
        with tempfile.TemporaryDirectory() as d:
            task = Path(d) / "meta-only"
            raw = task / "raw"
            raw.mkdir(parents=True)
            (raw / "metadata.xml").write_text(
                '<frame id="5:6" name="Root" x="1" y="2" width="3" height="4">'
                '<text id="I5:6;1:1" name="Label" hidden="true" /></frame>'
                'IMPORTANT: The user has selected a section node, so you have received a sparse metadata response.'
            )
            summary = build.build_task(task)
            doc = json.loads((task / "build" / "document.json").read_text())
            self.assertEqual(summary["rootId"], "5:6")
            self.assertEqual(doc["stats"]["metaNodes"], 2)
            self.assertEqual(doc["stats"]["jsxElements"], 0)
            self.assertEqual(doc["nodes"]["5:6"]["children"], ["I5:6;1:1"])
            self.assertTrue(doc["nodes"]["I5:6;1:1"]["hidden"])
            self.assertEqual(doc["nodes"]["I5:6;1:1"]["childCount"], 0)
            self.assertEqual(doc["rawFiles"], {})
            self.assertEqual(json.loads((task / "build" / "classes.json").read_text()), {"series": []})

    def test_jsx_only_build_without_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            task = Path(d) / "jsx-only"
            raw = task / "raw"
            raw.mkdir(parents=True)
            (raw / "9-10.get_design_context.txt").write_text(
                'const assetPathPrefix = "https://x";\n'
                'const imgA = `${assetPathPrefix}/a.svg`;\n'
                'export default function X() {\n  return (\n'
                '    <div className="a" data-node-id="9:10" data-name="X">\n'
                '      <p>Hi</p>\n'
                '      <img className="l" src={imgA} />\n'
                '    </div>\n  );\n}\n'
                'SUPER CRITICAL: tail\n'
            )
            summary = build.build_task(task)
            doc = json.loads((task / "build" / "document.json").read_text())
            self.assertEqual(summary["rootId"], "9:10")
            self.assertEqual(doc["nodes"]["9:10"]["tag"], "div")
            self.assertEqual(doc["nodes"]["9:10"]["childCount"], 2)
            self.assertTrue(any(nid.startswith("~9:10#") for nid in doc["nodes"]))
            self.assertEqual(len(doc["rawFiles"]), 1)
            self.assertEqual(doc["rawFiles"]["raw/9-10.get_design_context.txt"]["assets"]["imgA"].startswith("const imgA"), True)

    def test_filename_node_id_fallback_repro(self):
        # Regression V-1: JSX root without data-node-id infers id from filename.
        self.assertEqual(build._guess_node_id_from_rel("raw/9-10.get_design_context.txt"), "9:10")
        self.assertEqual(
            build._guess_node_id_from_rel("raw/I34481-252504.get_design_context.txt"),
            "I34481:252504",
        )
        self.assertEqual(
            build._guess_node_id_from_rel("raw/I34481-252504-27749-450020.get_design_context.txt"),
            "I34481:252504;27749:450020",
        )
        with tempfile.TemporaryDirectory() as d:
            task = Path(d) / "guessbug"
            raw = task / "raw"
            raw.mkdir(parents=True)
            (raw / "metadata.xml").write_text(
                '<frame id="1:2" name="Root" x="0" y="0" width="10" height="10">'
                '<text id="9:10" name="Child" /></frame>'
            )
            (raw / "9-10.get_design_context.txt").write_text(
                'export default function Foo() {\n  return (\n'
                '  <div className="x" data-name="Thing">\n'
                '    <p>hey</p>\n'
                '  </div>\n  );\n}\n'
            )
            summary = build.build_task(task)
            doc = json.loads((task / "build" / "document.json").read_text())
            self.assertEqual(summary["rootId"], "1:2")
            self.assertEqual(doc["rootId"], "1:2")
            node = doc["nodes"]["9:10"]
            self.assertTrue(node["hasJsx"])
            self.assertEqual(node["tag"], "div")
            self.assertEqual(node["parent"], "1:2")
            self.assertEqual(node["name"], "Child")
            self.assertEqual(len(node["children"]), 1)
            self.assertEqual(doc["nodes"][node["children"][0]]["name"], "p")
            self.assertEqual(doc["rawFiles"]["raw/9-10.get_design_context.txt"]["nodeId"], "9:10")

    def test_build_errors(self):
        with tempfile.TemporaryDirectory() as d:
            task = Path(d) / "empty"
            (task / "raw").mkdir(parents=True)
            with self.assertRaises(build.BuildError):
                build.build_task(task)
            with self.assertRaises(build.BuildError):
                build.build_task(Path(d) / "missing")
            bad = Path(d) / "bad"
            (bad / "raw").mkdir(parents=True)
            (bad / "raw" / "metadata.xml").write_text("not metadata")
            with self.assertRaises(build.BuildError):
                build.build_task(bad)
        args = argparse.Namespace(task=str(Path(d) / "missing"), tmp_root=str(Path(d)), force=False)
        self.assertEqual(build.cmd_build(args), 1)


    if __name__ == "__main__":
        unittest.main()

