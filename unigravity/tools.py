"""Built-in Unigravity MCP workspace tools registered via ToolRegistry."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from unigravity.errors import ToolExecutionError
from unigravity.mounts import (
    IGNORED_DIRS,
    ExtraMount,
    is_secret_or_blocked,
    linked,
    mcp_path,
)
from unigravity.registry import ToolRegistry

MAX_SEARCH_FILE_BYTES = 512 * 1024  # 512 KB cap per file during search_code
MAX_SEARCH_RESULTS = 2000


@dataclass(frozen=True)
class ToolContext:
    """Injected runtime callbacks so tools stay decoupled from FastAPI & SQLite."""

    get_workspace_dir: Callable[[], Path]
    get_extra_folders: Callable[[], Sequence[ExtraMount | dict]]
    save_backup: Callable[[str, str | None, str], int]
    commit: Callable[[Path, bytes | None, bytes, str], int] | None = None
    observe: Callable[[bytes], None] | None = None


def _search_root(
    root: Path,
    mount_root: Path,
    needle: str,
    case_sensitive: bool,
    max_results: int,
    matches: list[str],
) -> bool:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in IGNORED_DIRS
                             and not is_secret_or_blocked(Path(dirpath) / d, mount_root)
                             and not linked(Path(dirpath) / d))
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if is_secret_or_blocked(fpath, mount_root):
                continue
            try:
                if linked(fpath) or not fpath.is_file() or fpath.stat().st_nlink != 1 or fpath.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                text = fpath.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            rel = fpath.relative_to(mount_root).as_posix()
            for idx, line in enumerate(text.splitlines(), start=1):
                hay = line if case_sensitive else line.lower()
                if needle in hay:
                    matches.append(f"{rel}:{idx}: {line.strip()[:160]}")
                    if len(matches) >= max_results:
                        return True
    return False


def build_default_registry() -> ToolRegistry:
    """Explicitly register all built-in Unigravity MCP tools (PyInstaller-safe)."""
    registry = ToolRegistry()

    @registry.tool(
        name="list_files",
        description="List the open project's files and folders. Returns current workspace context.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative directory path (default '.')",
                    "default": ".",
                }
            },
        },
    )
    def list_files(args: dict[str, Any], ctx: ToolContext) -> str:
        raw = args.get("path", ".")
        ws_dir = ctx.get_workspace_dir()
        target = mcp_path(ws_dir, raw, directory=True)
        if not target.is_dir():
            raise ToolExecutionError("Directory not found.")
        items = []
        for p in sorted(target.iterdir(), key=lambda x: x.name.lower()):
            if p.name in IGNORED_DIRS or is_secret_or_blocked(p, ws_dir) or linked(p):
                continue
            if p.is_file() and p.stat().st_nlink != 1:
                continue
            items.append(p.name + ("/" if p.is_dir() else ""))
        return "\n".join(items[:200]) or "(empty directory)"

    @registry.tool(
        name="get_project_tree",
        description="Show the open project's directory tree without reading files. Marks depth and 500-entry truncation.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative starting directory", "default": "."},
                "depth": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3},
            },
        },
    )
    def get_project_tree(args: dict[str, Any], ctx: ToolContext) -> str:
        root = ctx.get_workspace_dir()
        start = mcp_path(root, args.get("path", "."), directory=True)
        relative = start.relative_to(root)
        if not start.is_dir() or any(part.lower() in IGNORED_DIRS for part in relative.parts):
            raise ToolExecutionError("Directory not found.")
        depth = args.get("depth", 3)
        if type(depth) is not int or not 1 <= depth <= 10:
            raise ToolExecutionError("depth must be an integer from 1 to 10.")
        lines = [relative.as_posix() + "/"]

        def visit(folder: Path, level: int) -> bool:
            children = folder.iterdir()
            if level <= depth:
                children = sorted(children, key=lambda p: (p.name.lower(), p.name))
            for child in children:
                if child.name.lower() in IGNORED_DIRS or is_secret_or_blocked(child, root) or linked(child):
                    continue
                directory = child.is_dir()
                if not directory and (not child.is_file() or child.stat().st_nlink != 1):
                    continue
                if level > depth:
                    lines[-1] += " [truncated: depth]"
                    break
                if len(lines) > 500:
                    lines.append("... [truncated: 500 entries]")
                    return False
                lines.append("  " * level + child.name + ("/" if directory else ""))
                if directory and not visit(child, level + 1):
                    return False
            return True

        visit(start, 1)
        return "\n".join(lines)

    @registry.tool(
        name="read_file",
        description="Read a project text file. Use the returned revision and selection for edits.",
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Relative file path"}},
            "required": ["path"],
        },
    )
    def read_file(args: dict[str, Any], ctx: ToolContext) -> str:
        data = mcp_path(ctx.get_workspace_dir(), args["path"]).read_bytes()
        if ctx.observe:
            ctx.observe(data)
        return data.decode("utf-8")

    @registry.tool(
        name="search_code",
        description="Search the open project for text. Return up to 2,000 matching lines with relative paths and line numbers in one response.",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Text to search for"},
                "path": {
                    "type": "string",
                    "description": "Relative folder to search inside (default '.')",
                    "default": ".",
                },
                "case_sensitive": {
                    "type": "boolean",
                    "description": "Match exact case (default false)",
                    "default": False,
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum matching lines to return (default 2,000). Request fewer for shorter results.",
                    "default": MAX_SEARCH_RESULTS,
                    "maximum": MAX_SEARCH_RESULTS,
                },
            },
            "required": ["query"],
        },
    )
    def search_code(args: dict[str, Any], ctx: ToolContext) -> str:
        query = str(args["query"])
        if not query:
            raise ToolExecutionError("query cannot be empty")
        raw_path = args.get("path", ".")
        ws_dir = ctx.get_workspace_dir()
        root = mcp_path(ws_dir, raw_path, directory=True)
        if not root.is_dir():
            raise ToolExecutionError("Directory not found.")
        case_sensitive = bool(args.get("case_sensitive", False))
        max_results = max(1, min(int(args.get("max_results", MAX_SEARCH_RESULTS)), MAX_SEARCH_RESULTS))
        needle = query if case_sensitive else query.lower()

        matches: list[str] = []
        capped = _search_root(root, ws_dir, needle, case_sensitive, max_results, matches)
        if capped:
            return "\n".join(matches) + f"\n... (capped at {max_results} matches)"
        return "\n".join(matches) or f"No matches found for '{query}'."

    @registry.tool(
        name="create_file",
        description="Create a project file using revision 'absent'. To overwrite, read it first and supply its revision and overwrite=true.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path to create"},
                "content": {"type": "string", "description": "UTF-8 text content to write"},
                "overwrite": {
                    "type": "boolean",
                    "description": "Allow overwriting if file already exists (default false)",
                    "default": False,
                },
            },
            "required": ["path", "content"],
        },
    )
    def create_file(args: dict[str, Any], ctx: ToolContext) -> str:
        raw_path = str(args["path"])
        content = str(args["content"])
        overwrite = bool(args.get("overwrite", False))
        root = ctx.get_workspace_dir()
        target = mcp_path(root, raw_path)
        label = target.relative_to(root).as_posix()

        prev_content: str | None = None
        if target.exists():
            if not overwrite:
                raise ToolExecutionError(f"File '{raw_path}' already exists. Pass overwrite=true or use edit_file.")
            previous = target.read_bytes()
            prev_content = previous.decode("utf-8")

        action = "create_overwrite" if prev_content is not None else "create"
        if ctx.commit:
            backup_id = ctx.commit(target, previous if prev_content is not None else None, content.encode(), action)
        else:
            backup_id = ctx.save_backup(label, prev_content, action)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode())
        return f"Created {label} ({len(content)} chars, backup #{backup_id})."

    @registry.tool(
        name="edit_file",
        description="Replace one exact text block after read_file. Supply its revision and selection.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path"},
                "old_text": {"type": "string", "description": "Exact text to find"},
                "new_text": {"type": "string", "description": "Replacement text"},
            },
            "required": ["path", "old_text", "new_text"],
        },
    )
    def edit_file(args: dict[str, Any], ctx: ToolContext) -> str:
        raw_path = str(args["path"])
        root = ctx.get_workspace_dir()
        target = mcp_path(root, raw_path)
        label = target.relative_to(root).as_posix()
        previous = target.read_bytes()
        content = previous.decode("utf-8")
        old_text = args["old_text"]
        if old_text not in content:
            raise ToolExecutionError("old_text not found in file")
        updated = content.replace(old_text, args["new_text"], 1)
        if ctx.commit:
            backup_id = ctx.commit(target, previous, updated.encode(), "edit")
        else:
            backup_id = ctx.save_backup(label, content, "edit")
            target.write_bytes(updated.encode())
        return f"Updated {label} successfully (backup #{backup_id})."

    return registry
