"""Query CLI tests for figma-boy task 02 (outline/find/slice/text/stats/list)."""
from __future__ import annotations

import contextlib
import io
import json
import re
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

from figma_boy_lib import build, cli, query, render  # noqa: E402


def run_cli(argv):
    """Run cli.main capturing stdout/stderr; return (rc, stdout, stderr)."""
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class QueryFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (FIXTURE / "res.json").is_file():
            raise unittest.SkipTest("fixture not available")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.task_dir = cls.root / "fixture"
        raw = cls.task_dir / "raw"
        raw.mkdir(parents=True)
        (raw / "metadata.xml").write_text(
            json.loads((FIXTURE / "res.json").read_text(encoding="utf-8")),
            encoding="utf-8",
        )
        for f in sorted((FIXTURE / "nodes").glob("*.txt")):
            shutil.copyfile(f, raw / (f.stem + ".get_design_context.txt"))
        build.build_task(cls.task_dir)
        cls.doc = json.loads((cls.task_dir / "build" / "document.json").read_text(encoding="utf-8"))
        cls.root_arg = str(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

# ---- outline -----------------------------------------------------------------
    def test_outline_root(self):
        rc, out, err = run_cli(["outline", "fixture", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertEqual(
            lines[0],
            '# outline 34481:253368 section "Банковская гарантия Банка-партнера" — 34 children',
        )
        self.assertEqual(len(lines) - 1, 34)
        self.assertLess(len(out.encode("utf-8")), 5 * 1024)
        joined = "\n".join(lines)
        self.assertIn("34481:252504 | instance |", joined)
        self.assertIn("| 4 | Desktop/Поставщик", joined)
        # flags only on relevant lines
        for line in lines[1:]:
            parts = [p.strip() for p in line.split("|")]
            if "hidden" in line:
                self.assertIn("hidden", parts[-1])
            if "no-jsx" in line:
                self.assertIn("no-jsx", parts[-1])
        # meta-only root children (vectors) carry no-jsx; JSX children do not
        vec_line = next(l for l in lines if l.startswith("34489:253369 "))
        self.assertTrue(vec_line.endswith("| no-jsx"))
        inst_line = next(l for l in lines if l.startswith("34481:252504 "))
        self.assertNotIn("| hidden", inst_line)
        self.assertNotIn("no-jsx", inst_line)

    def test_outline_node_shows_jsx_children(self):
        rc, out, err = run_cli(["outline", "fixture", "34481:252504", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn('instance "Desktop/Поставщик" — 4 children', out)
        self.assertIn("CPP - Header Supplier", out)
        self.assertIn("Content section", out)
        self.assertIn("CPP - Footer", out)
        self.assertNotIn("<div", out)
        meta_line = next(l for l in out.splitlines() if "Title section" in l)
        self.assertIn("no-jsx", meta_line)
        self.assertIn("hidden", meta_line)

    def test_outline_leaf_and_unknown_and_missing_build(self):
        rc, out, err = run_cli(["outline", "fixture", "34489:253369", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn("(no children)", out)
        self.assertEqual(len(out.splitlines()), 2)

        rc, out, err = run_cli(["outline", "fixture", "no:such", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 1)
        self.assertIn("node not found: no:such", err)
        self.assertEqual(out, "")

        rc, out, err = run_cli(["outline", "missing-task", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 1)
        self.assertIn("task directory not found", err)
        self.assertIn("fetch", err)

        # Task dir exists but no document.json.
        raw_only = self.root / "rawonly"
        (raw_only / "raw").mkdir(parents=True)
        rc, out, err = run_cli(["outline", "rawonly", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 1)
        self.assertIn("document not built", err)
        self.assertIn("build", err)

    # ---- find -------------------------------------------------------------------
    def test_find_text_name_case_limit_and_regex(self):
        rc, out, err = run_cli(["find", "fixture", "Отменить заявку", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn("| text |", out)
        self.assertIn("Отменить заявку", out)
        first = out.splitlines()[0]
        nid = first.split(" | ")[0]
        self.assertIn(nid, self.doc["nodes"])

        rc, out, err = run_cli(["find", "fixture", "отменить заявку", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn("Отменить заявку", out)

        rc, out, err = run_cli(["find", "fixture", "RITH-Button", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn("RITH-Button/Grayscale/MD", out)
        self.assertIn("| name |", out)

        rc, out, err = run_cli(["find", "fixture", "RITH-Button", "--limit", "2", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertRegex(lines[2], r"^\.\.\. \(|\(\d+ more\)$")

        rc, out, err = run_cli(["find", "fixture", r"RITH-(Button|Item)", "--regex", "--limit", "3", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn("RITH-", out)

        rc, out, err = run_cli(["find", "fixture", "[", "--regex", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 1)
        self.assertIn("invalid regex", err)

        rc, out, err = run_cli(["find", "fixture", "definitely-not-present-xyz", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "(no matches)\n")

        # Snippets never exceed 120 chars.
        rc, out, err = run_cli(["find", "fixture", "Desktop/Поставщик", "--limit", "5", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        for line in out.splitlines():
            if line.startswith("..."):
                continue
            snippet = line.split(" | ", 3)[3]
            self.assertLessEqual(len(snippet), 120)

    # ---- slice ------------------------------------------------------------------
    def _slice(self, node_id, *extra):
        return run_cli(["slice", "fixture", node_id, *extra, "--tmp-root", self.root_arg])

    def test_slice_leaf_exact_and_text(self):
        nid = "-34481:248709#178"
        node = self.doc["nodes"][nid]
        sp = node["span"]
        raw = (self.task_dir / sp["file"]).read_text(encoding="utf-8")
        expected = raw[sp["start"]:sp["end"]] + "\n"
        rc, out, err = self._slice(nid)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, expected)
        self.assertIn('className="leading-[var(--symbol\\/primary\\/line-height\\/md,20px)]"', out)
        self.assertIn("Отменить заявку", out)

    def test_slice_depth_semantics_and_refs(self):
        modal = "34944:470352"
        outputs = {}
        for d in (0, 1, 2):
            rc, out, err = self._slice(modal, "--depth", str(d))
            self.assertEqual(rc, 0, err)
            outputs[d] = out
        self.assertLess(len(outputs[0]), len(outputs[1]))
        self.assertLess(len(outputs[1]), len(outputs[2]))
        self.assertLess(len(outputs[1].encode("utf-8")), 2048)

        # depth 0: selected opening tag + direct refs + closing
        self.assertEqual(outputs[0].count("figma-boy-ref"), 1)
        self.assertIn("layer-drawer", outputs[0])
        self.assertNotIn("<div className=\"content-stretch", outputs[0])

        # depth 1: direct child rendered as shell, grandchild ref only
        self.assertEqual(outputs[1].count("figma-boy-ref"), 1)
        self.assertIn('data-node-id="I34944:470352;2024:24972"', outputs[1])
        self.assertIn("layer-drawer", outputs[1])
        self.assertIn("drawer-sheet", outputs[1])  # ref to grandchild
        self.assertNotIn("♦ RITH-Popover", outputs[1])

        # depth 2: grandchild shell rendered, its children refs
        self.assertGreater(outputs[2].count("figma-boy-ref"), 1)
        self.assertIn('data-name="drawer-sheet"', outputs[2])

        # Exact ref comment format
        ref_re = re.compile(
            r'\{/\* figma-boy-ref \S+ "[^"]*" \S+ kids=\d+ bytes=[0-9.]+[KMG]?B — figma-boy slice \S+ \*/\}'
        )
        for out in outputs.values():
            for m in re.finditer(r"\{/\* figma-boy-ref .*? \*/\}", out):
                self.assertRegex(m.group(0), ref_re)

        # Opening tag preserved exactly
        node = self.doc["nodes"][modal]
        sp = node["span"]
        raw = (self.task_dir / sp["file"]).read_text(encoding="utf-8")
        open_tag = raw[sp["start"]:sp["openEnd"]]
        self.assertTrue(outputs[0].startswith(open_tag + "\n"))
        self.assertTrue(outputs[1].startswith(open_tag + "\n"))
        self.assertTrue(outputs[0].rstrip().endswith("</div>"))

    def test_slice_full_equals_raw_subtree_dedented(self):
        for nid in ("-34481:248709#178", "-34481:248709#45", "I34944:470352;2024:25139", "34481:248329"):
            node = self.doc["nodes"][nid]
            sp = node["span"]
            raw = (self.task_dir / sp["file"]).read_text(encoding="utf-8")
            expected = "\n".join(render.dedent_lines(raw[sp["start"]:sp["end"]])) + "\n"
            rc, out, err = self._slice(nid, "--full", "--no-defs")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out, expected, nid)
            # full includes deeper descendants rather than refs
            self.assertNotIn("figma-boy-ref", out)

    def test_slice_defs_helpers_assets_compact(self):
        # Custom component helper.
        point = "-34481:252504#120"
        rc, out, err = self._slice(point)
        self.assertEqual(rc, 0, err)
        self.assertIn("type PointProps", out)
        self.assertIn("function Point(", out)
        self.assertIn("<Point ", out)
        self.assertIn("\n\n<Point ", out)
        rc, out_nd, err = self._slice(point, "--no-defs")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("function Point(", out_nd)
        self.assertNotIn("type PointProps", out_nd)
        self.assertTrue(out_nd.startswith("<Point "))

        # Image asset + prefix.
        img = "-34481:248709#45"
        rc, out, err = self._slice(img)
        self.assertEqual(rc, 0, err)
        self.assertIn("const assetPathPrefix", out)
        self.assertIn("const imgLogo", out)
        self.assertIn("src={imgLogo}", out)
        rc, out_nd, err = self._slice(img, "--no-defs")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("const assetPathPrefix", out_nd)
        self.assertNotIn("const imgLogo", out_nd)
        self.assertIn("src={imgLogo}", out_nd)

        # Compact: smaller / fewer newlines, exact attr strings preserved.
        rc, normal, err = self._slice("34944:470352", "--full", "--no-defs")
        self.assertEqual(rc, 0, err)
        rc, compact, err = self._slice("34944:470352", "--full", "--no-defs", "--compact")
        self.assertEqual(rc, 0, err)
        self.assertLess(len(compact), len(normal))
        self.assertEqual(compact.count("\n"), 1)
        node = self.doc["nodes"]["34944:470352"]
        sp = node["span"]
        raw = (self.task_dir / sp["file"]).read_text(encoding="utf-8")
        open_tag = raw[sp["start"]:sp["openEnd"]]
        self.assertIn(open_tag, compact)
        self.assertIn("relative size-full", compact)
        # Compact with defs keeps defs separable but markup single-line-ish.
        rc, comp_defs, err = self._slice("-34481:248709#45", "--compact")
        self.assertEqual(rc, 0, err)
        self.assertIn("const imgLogo", comp_defs)
        self.assertIn("<img alt=\"\"", comp_defs)

    def test_slice_meta_only_unknown_and_compact(self):
        # Root is meta-only.
        rc, out, err = self._slice("34481:253368")
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("# slice 34481:253368 section"))
        self.assertIn("meta-only: no JSX", lines[1])
        self.assertIn("fetch-node", lines[2])
        self.assertIn("--node-id", lines[2])
        self.assertIn("34481:253368", lines[2])
        self.assertEqual(len(lines) - 3, 34)
        self.assertNotIn("figma-boy-ref", out)

        rc, out, err = self._slice("I34481:252504;27749:450021")
        self.assertEqual(rc, 0, err)
        self.assertIn("meta-only: no JSX", out)
        self.assertIn("(no children)", out)
        hint = next(l for l in out.splitlines() if l.startswith("hint:"))
        self.assertIn("fetch-node", hint)
        self.assertIn("--node-id", hint)
        self.assertIn("I34481:252504;27749:450021", hint)

        rc, out, err = self._slice("doesnotexist")
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("node not found: doesnotexist", err)
        self.assertIn("outline", err)
        self.assertIn("find", err)

    # ---- text -------------------------------------------------------------------
    def test_text_leaf_child_order_meta_and_errors(self):
        rc, out, err = run_cli(["text", "fixture", "-34481:248709#178", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "Отменить заявку\n")

        rc, out, err = run_cli(["text", "fixture", "34944:470352", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines(), ["Обеспечение исполнения контракта", "Сохранить"])

        rc, out, err = run_cli(["text", "fixture", "-34481:252504#118", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines(), ["Отправка документов", "в ЕИС"])

        rc, out, err = run_cli(["text", "fixture", "34481:253368", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn("meta-only node", out)
        self.assertIn("no JSX text", out)
        self.assertEqual(len(out.splitlines()), 2)
        self.assertIn("fetch-node", out.splitlines()[1])
        self.assertIn("--node-id", out.splitlines()[1])
        self.assertIn("34481:253368", out.splitlines()[1])

        rc, out, err = run_cli(["text", "fixture", "missing:1", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 1)
        self.assertIn("node not found: missing:1", err)

    # ---- stats / list -----------------------------------------------------------
    def test_stats_json(self):
        rc, out, err = run_cli(["stats", "fixture", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.count("\n"), 1)
        data = json.loads(out)
        self.assertEqual(data["task"], "fixture")
        self.assertEqual(data["taskDir"], str(self.task_dir.resolve()))
        self.assertEqual(data["rootId"], "34481:253368")
        self.assertEqual(data["rawFiles"]["count"], 22)
        self.assertEqual(data["rawFiles"]["bytes"], 1609144)
        self.assertEqual(data["nodes"]["total"], len(self.doc["nodes"]))
        self.assertEqual(sum(data["nodes"]["bySource"].values()), len(self.doc["nodes"]))
        self.assertEqual(data["search"], len(self.doc["search"]))
        self.assertEqual(data["classes"], 313)
        self.assertEqual(
            data["documentBytes"], (self.task_dir / "build" / "document.json").stat().st_size
        )
        rc, out, err = run_cli(["stats", "missing-task", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 1)
        self.assertIn("fetch", err)

    def test_list_tasks(self):
        rc, out, err = run_cli(["list", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        line = next(l for l in out.splitlines() if l.startswith("fixture |"))
        fields = [p.strip() for p in line.split("|")]
        self.assertEqual(fields[0], "fixture")
        self.assertEqual(fields[1], "34481:253368")
        self.assertEqual(fields[2], "22")
        self.assertTrue(fields[3].endswith("B"))
        self.assertEqual(fields[4], "yes")

        empty = self.root / "emptyroot"
        empty.mkdir()
        rc, out, err = run_cli(["list", "--tmp-root", str(empty)])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "(no tasks)")

        # Unbuilt task with raw responses listed as built=no.
        unbuilt = empty / "pending"
        (unbuilt / "raw").mkdir(parents=True)
        (unbuilt / "raw" / "1-2.get_design_context.txt").write_text("<div id='1:2' />", encoding="utf-8")
        rc, out, err = run_cli(["list", "--tmp-root", str(empty)])
        self.assertEqual(rc, 0, err)
        line = out.strip()
        fields = [p.strip() for p in line.split("|")]
        self.assertEqual(fields[0], "pending")
        self.assertEqual(fields[2], "1")
        self.assertEqual(fields[4], "no")

    def test_cli_subprocess_smoke(self):
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "figma_boy.py"),
                "slice",
                "fixture",
                "-34481:248709#178",
                "--tmp-root",
                self.root_arg,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Отменить заявку", proc.stdout)


class MetadataOnlyFixtureTests(unittest.TestCase):
    """Queries against a metadata-only build (no get_design_context raw files)."""

    @classmethod
    def setUpClass(cls):
        if not (FIXTURE / "res.json").is_file():
            raise unittest.SkipTest("fixture not available")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.task_dir = cls.root / "metaonly"
        raw = cls.task_dir / "raw"
        raw.mkdir(parents=True)
        (raw / "metadata.xml").write_text(
            json.loads((FIXTURE / "res.json").read_text(encoding="utf-8")),
            encoding="utf-8",
        )
        build.build_task(cls.task_dir)
        cls.doc = json.loads((cls.task_dir / "build" / "document.json").read_text(encoding="utf-8"))
        cls.root_arg = str(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_metadata_only_build_has_no_jsx(self):
        raw_jsx = sorted((self.task_dir / "raw").glob("*.get_design_context.txt"))
        self.assertEqual(raw_jsx, [])
        nodes = self.doc["nodes"]
        self.assertTrue(nodes)
        for node in nodes.values():
            self.assertEqual(node.get("source"), "meta")
            self.assertFalse(node.get("hasJsx"))
        self.assertEqual(self.doc["rootId"], "34481:253368")

    def test_outline_metadata_children_have_no_jsx_flags(self):
        rc, out, err = run_cli(["outline", "metaonly", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("# outline 34481:253368 section"))
        self.assertEqual(len(lines) - 1, 34)
        joined = "\n".join(lines)
        self.assertIn("34481:252504 | instance |", joined)
        self.assertIn("Desktop/Поставщик", joined)
        for line in lines[1:]:
            flags = [p.strip() for p in line.split("|")][-1].split(",")
            self.assertIn("no-jsx", flags, line)

        rc, out, err = run_cli(["outline", "metaonly", "34481:252504", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn('instance "Desktop/Поставщик" — 4 children', out)
        meta_line = next(l for l in out.splitlines() if "Title section" in l)
        self.assertIn("no-jsx", meta_line)
        self.assertIn("hidden", meta_line)

    def test_find_metadata_names(self):
        rc, out, err = run_cli(["find", "metaonly", "RITH-Button", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn("RITH-Button", out)
        self.assertIn("| name |", out)
        first = out.splitlines()[0]
        nid = first.split(" | ")[0]
        self.assertIn(nid, self.doc["nodes"])

        rc, out, err = run_cli(["find", "metaonly", "Desktop/Поставщик", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn("34481:252504", out)
        self.assertIn("| name |", out)

    def test_find_metadata_only_no_match_prints_hint(self):
        rc, out, err = run_cli(
            ["find", "metaonly", "definitely-not-present-xyz", "--tmp-root", self.root_arg]
        )
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], "(no matches)")
        hint = lines[1]
        self.assertTrue(hint.startswith("hint:"))
        self.assertIn("names", hint)
        self.assertIn("visible texts", hint)
        self.assertIn("fetch-node", hint)
        self.assertIn("--node-id", hint)
        self.assertIn("metaonly", hint)

    def test_slice_metadata_only_prints_fetch_hint(self):
        rc, out, err = run_cli(["slice", "metaonly", "34481:253368", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertIn("meta-only: no JSX", lines[1])
        hint = lines[2]
        self.assertIn("fetch-node", hint)
        self.assertIn("--node-id", hint)
        self.assertIn("34481:253368", hint)
        self.assertIn("metaonly", hint)
        self.assertEqual(len(lines) - 3, 34)

        rc, out, err = run_cli(["slice", "metaonly", "34481:252504", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        self.assertIn("meta-only: no JSX", out)
        hint = next(l for l in out.splitlines() if l.startswith("hint:"))
        self.assertIn("fetch-node", hint)
        self.assertIn("--node-id", hint)
        self.assertIn("34481:252504", hint)

    def test_text_metadata_only_prints_fetch_hint(self):
        rc, out, err = run_cli(["text", "metaonly", "34481:253368", "--tmp-root", self.root_arg])
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("(meta-only node 34481:253368:", lines[0])
        self.assertIn("no JSX text", lines[0])
        hint = lines[1]
        self.assertIn("fetch-node", hint)
        self.assertIn("--node-id", hint)
        self.assertIn("34481:253368", hint)
        self.assertIn("metaonly", hint)


class QuerySyntheticTests(unittest.TestCase):
    def test_small_task_compact_defs_and_text_dedup(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            task = root / "tiny"
            raw = task / "raw"
            raw.mkdir(parents=True)
            (raw / "7-8.get_design_context.txt").write_text(
                'const assetPathPrefix = "https://x";\n'
                'const imgA = `${assetPathPrefix}/a.svg`;\n'
                '\n'
                'type DotProps = { className?: string; };\n'
                'function Dot({ className }: DotProps) {\n'
                '  return <span className={className} />;\n'
                '}\n'
                '\n'
                'export default function T() {\n'
                '  return (\n'
                '    <div className="box" data-node-id="7:8" data-name="Tiny">\n'
                '      <p>Hello</p>\n'
                '      <p>Hello</p>\n'
                '      <Dot className="d" />\n'
                '      <img className="i" src={imgA} />\n'
                '      {someVar}\n'
                '      <p>World</p>\n'
                '    </div>\n'
                '  );\n'
                '}\n',
                encoding="utf-8",
            )
            build.build_task(task)
            root_arg = str(root)

            rc, out, err = run_cli(["slice", "tiny", "7:8", "--depth", "1", "--tmp-root", root_arg])
            self.assertEqual(rc, 0, err)
            self.assertIn("function Dot(", out)
            self.assertIn("const imgA", out)
            self.assertIn("const assetPathPrefix", out)
            self.assertIn('<p>Hello</p>', out)
            self.assertIn('<img className="i" src={imgA} />', out)
            # ref format for Dot rendered child? Dot is leaf self-closing => exact markup.
            self.assertIn("<Dot className=\"d\" />", out)

            rc, out, err = run_cli(["slice", "tiny", "7:8", "--depth", "1", "--no-defs", "--tmp-root", root_arg])
            self.assertEqual(rc, 0, err)
            self.assertNotIn("function Dot(", out)
            self.assertNotIn("const IngA", out)

            rc, out, err = run_cli(["slice", "tiny", "7:8", "--depth", "0", "--compact", "--no-defs", "--tmp-root", root_arg])
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.count("\n"), 1)
            self.assertIn('className="box"', out)

            doc = json.loads((task / "build" / "document.json").read_text(encoding="utf-8"))
            root_node = doc["nodes"]["7:8"]
            rc, out, err = run_cli(["text", "tiny", "7:8", "--tmp-root", root_arg])
            self.assertEqual(rc, 0, err)
            # Adjacent duplicate "Hello" collapsed; structural {someVar} skipped.
            self.assertEqual(out.splitlines(), ["Hello", "World"])

            # outline on leaf
            leaf_id = next(c for c in root_node["children"] if doc["nodes"][c].get("tag") == "p")
            rc, out, err = run_cli(["outline", "tiny", leaf_id, "--tmp-root", root_arg])
            self.assertEqual(rc, 0, err)
            self.assertIn("(no children)", out)

    def test_load_document_and_render_errors(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(query.QueryError):
                query.load_document("missing", d)
            task = Path(d) / "broken"
            (task / "raw").mkdir(parents=True)
            (task / "build").mkdir()
            (task / "build" / "document.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(query.QueryError):
                query.load_document("broken", d)
            rc, out, err = run_cli(["slice", "broken", "x", "--tmp-root", d])
            self.assertEqual(rc, 1)
            with self.assertRaises(render.RenderError):
                render.render_slice({}, d, "x")


if __name__ == "__main__":
    unittest.main()

