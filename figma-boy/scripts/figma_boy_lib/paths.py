"""Path and task-directory resolution helpers for figma-boy."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

SLUG_RE = re.compile(r"^[A-Za-z0-9_-]+$")
METADATA_REL = "raw/metadata.xml"
DOCUMENT_REL = "build/document.json"
CLASSES_REL = "build/classes.json"
DESIGN_CONTEXT_SUFFIX = ".get_design_context.txt"
INTERACTION_CONTEXT_SUFFIX = ".get_interaction_context.txt"
METADATA_SUFFIX = ".get_metadata.txt"


def find_repo_root(cwd: Optional[os.PathLike | str] = None) -> Path:
    """Return nearest ancestor containing .git, else cwd.

    FIGMA_BOY_REPO_ROOT overrides discovery when set and non-empty.
    """
    env_root = os.environ.get("FIGMA_BOY_REPO_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    cur = Path(cwd if cwd is not None else os.getcwd()).expanduser().resolve()
    if cur.is_file():
        cur = cur.parent
    start = cur
    while True:
        if (cur / ".git").exists():
            return cur
        if cur.parent == cur:
            return start
        cur = cur.parent


def tmp_root(
    args_root: Optional[os.PathLike | str] = None,
    env: Optional[dict] = None,
    cwd: Optional[os.PathLike | str] = None,
) -> Path:
    """Resolve tmp root: --tmp-root, FIGMA_BOY_TMP_ROOT, <repo>/.tmp/figma."""
    environ = os.environ if env is None else env
    base = Path(cwd if cwd is not None else os.getcwd()).expanduser().resolve()
    if args_root:
        p = Path(args_root).expanduser()
        return (p if p.is_absolute() else base / p).resolve()
    env_val = environ.get("FIGMA_BOY_TMP_ROOT")
    if env_val:
        p = Path(env_val).expanduser()
        return (p if p.is_absolute() else base / p).resolve()
    return (find_repo_root(base) / ".tmp" / "figma").resolve()


def resolve_task_dir(task: str, tmp_root_path: os.PathLike | str) -> Path:
    """Resolve a task slug (under tmp_root) or an explicit/existing path."""
    if task is None or str(task).strip() == "":
        raise ValueError("task name is empty")
    raw = str(task).strip()
    cwd = Path.cwd()
    candidate = Path(raw).expanduser()
    has_sep = "/" in raw or os.sep in raw or (os.altsep and os.altsep in raw)
    candidate_abs = (candidate if candidate.is_absolute() else cwd / candidate).resolve()
    if has_sep or candidate_abs.exists():
        return candidate_abs
    if not SLUG_RE.match(raw) or raw in (".", ".."):
        raise ValueError(f"Invalid task name: {raw!r}")
    return (Path(tmp_root_path).expanduser().resolve() / raw).resolve()


def safe_node_id(node_id: str) -> str:
    """Filesystem-safe node id used in raw response filenames."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(node_id))


def ensure_task_dir(task_dir: os.PathLike | str) -> Path:
    p = Path(task_dir).expanduser().resolve()
    (p / "raw").mkdir(parents=True, exist_ok=True)
    (p / "build").mkdir(parents=True, exist_ok=True)
    return p


def rel_posix(path: os.PathLike | str, base: os.PathLike | str) -> str:
    """Path relative to base using forward slashes."""
    p = Path(path).expanduser().resolve()
    b = Path(base).expanduser().resolve()
    try:
        return p.relative_to(b).as_posix()
    except ValueError:
        return p.as_posix()


def raw_rel(node_id: str, tool: str = "get_design_context") -> str:
    """Relative raw response path for a node id and MCP tool name."""
    return f"raw/{safe_node_id(node_id)}.{tool}.txt"


def metadata_rel() -> str:
    return METADATA_REL


def document_rel() -> str:
    return DOCUMENT_REL


def classes_rel() -> str:
    return CLASSES_REL


def resolve_under(task_dir: os.PathLike | str, rel: str) -> Path:
    """Resolve a manifest-relative path safely under task_dir."""
    base = Path(task_dir).expanduser().resolve()
    p = Path(rel)
    if p.is_absolute():
        return p.resolve()
    return (base / p).resolve()

