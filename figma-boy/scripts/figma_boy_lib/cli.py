"""CLI argument parsing and lazy command dispatch for figma-boy."""
from __future__ import annotations

import argparse
import sys
from typing import List, Optional


def _add_common(p: argparse.ArgumentParser, is_root: bool = False):
    if is_root:
        p.add_argument("--tmp-root", dest="tmp_root", default=None,
                       help="directory holding figma-boy task folders (default: <repo>/.tmp/figma)")
    else:
        p.add_argument("--tmp-root", dest="tmp_root", default=argparse.SUPPRESS,
                       help="directory holding figma-boy task folders (default: <repo>/.tmp/figma)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="figma-boy",
        description="Read Figma MCP response folders and query them compactly.",
    )
    _add_common(parser, is_root=True)
    sub = parser.add_subparsers(dest="cmd", metavar="COMMAND")

    p_build = sub.add_parser("build", help="build document index from raw/")
    p_build.add_argument("task", help="task slug or task directory path")
    p_build.add_argument("--force", action="store_true", help="force rebuild")
    _add_common(p_build)
    p_build.set_defaults(cmd="build")

    p_outline = sub.add_parser("outline", help="list children of a node")
    p_outline.add_argument("task", help="task slug or task directory path")
    p_outline.add_argument("node_id", nargs="?", default=None, help="node id (default: root)")
    _add_common(p_outline)
    p_outline.set_defaults(cmd="outline")

    p_find = sub.add_parser("find", help="search node names and visible texts")
    p_find.add_argument("task", help="task slug or task directory path")
    p_find.add_argument("query", help="substring or regex query")
    p_find.add_argument("--limit", type=int, default=30, help="maximum matches (default 30)")
    p_find.add_argument("--regex", action="store_true", help="treat query as regular expression")
    _add_common(p_find)
    p_find.set_defaults(cmd="find")

    p_slice = sub.add_parser("slice", help="render a JSX slice for a node")
    p_slice.add_argument("task", help="task slug or task directory path")
    p_slice.add_argument("node_id", help="node id")
    p_slice.add_argument("--depth", type=int, default=1, help="levels below selected node (default 1)")
    p_slice.add_argument("--full", action="store_true", help="render entire selected subtree")
    p_slice.add_argument("--compact", action="store_true", help="compact whitespace output")
    p_slice.add_argument("--no-defs", dest="no_defs", action="store_true", help="omit helper/asset defs")
    _add_common(p_slice)
    p_slice.set_defaults(cmd="slice")

    p_text = sub.add_parser("text", help="list visible text under a node")
    p_text.add_argument("task", help="task slug or task directory path")
    p_text.add_argument("node_id", help="node id")
    _add_common(p_text)
    p_text.set_defaults(cmd="text")

    p_stats = sub.add_parser("stats", help="show build/raw statistics as JSON")
    p_stats.add_argument("task", help="task slug or task directory path")
    _add_common(p_stats)
    p_stats.set_defaults(cmd="stats")

    p_list = sub.add_parser("list", help="list tasks under tmp root")
    _add_common(p_list)
    p_list.set_defaults(cmd="list")

    p_fetch = sub.add_parser("fetch", help="fetch a Figma URL directly via MCP")
    p_fetch.add_argument("--url", required=True, help="Figma design/make URL")
    p_fetch.add_argument("--task", default=None, help="task name or directory")
    p_fetch.add_argument("--mcp-url", dest="mcp_url", default=None, help="MCP endpoint URL")
    p_fetch.add_argument("--token", default=None, help="bearer token for MCP endpoint")
    p_fetch.add_argument("--timeout-ms", dest="timeout_ms", type=int, default=30000,
                         help="per-request timeout in ms (default 30000)")
    p_fetch.add_argument("--max-nodes", dest="max_nodes", type=int, default=100,
                         help="maximum nodes to fetch (default 100)")
    p_fetch.add_argument("--force", action="store_true", help="refetch existing raw files")
    p_fetch.add_argument("--expand-all", dest="expand_all", action="store_true",
                         help="legacy eager mode: fetch root JSX and expand sparse children")
    _add_common(p_fetch)
    p_fetch.set_defaults(cmd="fetch")

    p_fetch_node = sub.add_parser("fetch-node", help="fetch selected node id(s) directly via MCP")
    p_fetch_node.add_argument("task", help="task slug or directory")
    p_fetch_node.add_argument("node_id", nargs="+", help="node id(s) to fetch")
    p_fetch_node.add_argument("--mcp-url", dest="mcp_url", default=None, help="MCP endpoint URL")
    p_fetch_node.add_argument("--token", default=None, help="bearer token for MCP endpoint")
    p_fetch_node.add_argument("--timeout-ms", dest="timeout_ms", type=int, default=30000,
                              help="per-request timeout in ms (default 30000)")
    p_fetch_node.add_argument("--force", action="store_true",
                              help="refetch metadata and requested nodes")
    _add_common(p_fetch_node)
    p_fetch_node.set_defaults(cmd="fetch-node")

    p_bridge = sub.add_parser("bridge", help="serve an MCP bridge queue for OpenCode tools.figma")
    p_bridge.add_argument("--url", required=True, help="Figma design/make URL")
    p_bridge.add_argument("--task", default=None, help="task name or directory")
    p_bridge.add_argument("--port", type=int, default=3879, help="listen port (default 3879)")
    p_bridge.add_argument("--host", default="127.0.0.1", help="listen host (default 127.0.0.1)")
    p_bridge.add_argument("--max-nodes", dest="max_nodes", type=int, default=100,
                          help="maximum nodes to fetch (default 100)")
    p_bridge.add_argument("--idle-timeout", dest="idle_timeout", type=int, default=900,
                          help="idle timeout in seconds (default 900)")
    p_bridge.add_argument("--force", action="store_true", help="refetch existing raw files")
    p_bridge.add_argument("--node-id", dest="node_id", action="append", default=None,
                          help="node id to fetch JSX for (repeatable)")
    p_bridge.add_argument("--expand-all", dest="expand_all", action="store_true",
                          help="legacy eager mode: fetch root JSX and expand sparse children")
    _add_common(p_bridge)
    p_bridge.set_defaults(cmd="bridge")

    return parser


def _dispatch(args) -> int:
    cmd = getattr(args, "cmd", None)
    if not cmd:
        build_parser().print_help()
        return 2
    if cmd == "build":
        from .build import cmd_build
        return cmd_build(args)
    if cmd in ("outline", "find", "slice", "text", "stats", "list"):
        try:
            from . import query as q
        except ImportError as exc:
            sys.stderr.write(
                f"figma-boy: command '{cmd}' is not available yet (missing figma_boy_lib.query: {exc})\n"
            )
            return 1
        handler = {
            "outline": "cmd_outline",
            "find": "cmd_find",
            "slice": "cmd_slice",
            "text": "cmd_text",
            "stats": "cmd_stats",
            "list": "cmd_list",
        }[cmd]
        fn = getattr(q, handler, None)
        if fn is None:
            sys.stderr.write(f"figma-boy: command '{cmd}' handler {handler} is not implemented yet\n")
            return 1
        return fn(args)
    if cmd == "fetch":
        try:
            from .fetch import cmd_fetch
        except ImportError as exc:
            sys.stderr.write(
                f"figma-boy: command 'fetch' is not available yet (missing figma_boy_lib.fetch: {exc})\n"
            )
            return 1
        return cmd_fetch(args)
    if cmd == "fetch-node":
        try:
            from .fetch import cmd_fetch_node
        except ImportError as exc:
            sys.stderr.write(
                f"figma-boy: command 'fetch-node' is not available yet (missing figma_boy_lib.fetch: {exc})\n"
            )
            return 1
        return cmd_fetch_node(args)
    if cmd == "bridge":
        try:
            from .bridge import cmd_bridge
        except ImportError as exc:
            sys.stderr.write(
                f"figma-boy: command 'bridge' is not available yet (missing figma_boy_lib.bridge: {exc})\n"
            )
            return 1
        return cmd_bridge(args)
    sys.stderr.write(f"figma-boy: unknown command: {cmd}\n")
    return 2


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return _dispatch(args)


if __name__ == "__main__":
    raise SystemExit(main())

