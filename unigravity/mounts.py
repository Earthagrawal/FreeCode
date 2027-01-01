"""Single security boundary for workspace mounting, secret blocking, and path resolution."""

from __future__ import annotations

import fnmatch
import os
import stat
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Sequence

from unigravity.config import MEMORY_DIR
from unigravity.errors import (
    MountAccessError,
    MountPermissionError,
    MountValidationError,
)

IGNORED_DIRS: frozenset[str] = frozenset({
    ".unigravity",
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    ".pip-cache",
    "tsnet-state",
    "web_panel_profile",
    "ide_webview_profile",
})

DIMMED_DIRS: frozenset[str] = IGNORED_DIRS | frozenset({"build", "dist"})

BLOCKED_DIR_PARTS: frozenset[str] = frozenset({
    ".unigravity",
    "tsnet-state",
    ".git",
    "web_panel_profile",
    "ide_webview_profile",
})

BLOCKED_FILE_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.key",
    "*.pem",
    # Protect databases from earlier installations too.
    "*code.db",
    "*code.db-*",
    "unigravity.db",
    "unigravity.db-*",
)

# Remain blocked from AI MCP tools, allowed inside the localhost human UI
LOCAL_UI_ALLOWED_DIRS: frozenset[str] = frozenset({".git"})
LOCAL_UI_ALLOWED_PATTERNS: tuple[str, ...] = (".env", ".env.*")


@dataclass(frozen=True)
class ExtraMount:
    id: int
    path: str
    alias: str
    writable: bool
    created_at: float = 0.0

    @classmethod
    def from_dict(cls, data: dict) -> "ExtraMount":
        return cls(
            id=int(data["id"]),
            path=str(data["path"]),
            alias=str(data["alias"]),
            writable=bool(data["writable"]),
            created_at=float(data.get("created_at", 0.0)),
        )


def validate_workspace_dir(raw_path: str) -> Path:
    """Block root drives (C:\\, D:\\, /), Windows system folders, and user home root."""
    if not raw_path or not raw_path.strip():
        raise MountValidationError("Selected path does not exist or is not a folder.")
    p = Path(raw_path).resolve()
    if not p.exists() or not p.is_dir():
        raise MountValidationError("Selected path does not exist or is not a folder.")
    if p == p.parent:
        raise MountValidationError("Root drives (like C:\\ or D:\\) cannot be mounted for safety.")
    if p.is_relative_to(MEMORY_DIR) or any(part.lower() == ".unigravity" for part in p.parts):
        raise MountValidationError("Private memory cannot be mounted.")

    home = Path.home().resolve()
    if p == home:
        raise MountValidationError("Your entire home folder cannot be mounted. Pick a specific project folder.")

    blocked_windows = {
        Path("C:/Windows").resolve(),
        Path("C:/Program Files").resolve(),
        Path("C:/Program Files (x86)").resolve(),
        Path("C:/Users").resolve(),
    }
    for b in blocked_windows:
        if p == b or (os.name == "nt" and str(p).lower() == str(b).lower()):
            raise MountValidationError(f"System folder '{p}' is blocked for safety.")
    return p


def is_secret_or_blocked(
    target: Path,
    mount_root: Path,
    *,
    allow_local_ui_files: bool = False,
) -> bool:
    """Return True if target escapes mount_root or hits a blocked secret file/folder."""
    # A broad home-directory mount must not share session data or its WAL files.
    if target.is_relative_to(MEMORY_DIR) or any(part.lower() == ".unigravity" for part in target.parts):
        return True
    try:
        rel_parts = target.relative_to(mount_root).parts
    except ValueError:
        return True

    blocked_dirs = BLOCKED_DIR_PARTS - LOCAL_UI_ALLOWED_DIRS if allow_local_ui_files else BLOCKED_DIR_PARTS
    blocked_pats = (
        tuple(p for p in BLOCKED_FILE_PATTERNS if p not in LOCAL_UI_ALLOWED_PATTERNS)
        if allow_local_ui_files
        else BLOCKED_FILE_PATTERNS
    )

    for part in rel_parts:
        low = part.lower()
        if low in blocked_dirs:
            return True
        if any(fnmatch.fnmatch(low, pat) for pat in blocked_pats):
            return True
    return False


def linked(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def mcp_path(root: Path, raw: str, *, directory: bool = False) -> Path:
    """Only canonical relative names in the selected folder. Reject Windows aliases too."""
    if not isinstance(raw, str) or raw != raw.strip():
        raise MountValidationError("Use a relative project path.")
    if directory and raw in ("", "."):
        return root
    target = root
    for part in raw.replace("\\", "/").split("/"):
        if (part in ("", ".", "..") or part.lower() == "@extra" or ":" in part or "\0" in part
                or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()):
            raise MountAccessError("Invalid project path.")
        target /= part
        if linked(target):
            raise MountAccessError("Linked paths are unavailable.")
    if target.resolve() != target or is_secret_or_blocked(target, root):
        raise MountAccessError("Protected project path.")
    if target.exists():
        info = target.stat()
        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
            raise MountAccessError("Expected an ordinary project directory or unlinked file.")
    return target


def _enforce_within_root(
    target: Path,
    root: Path,
    raw_path: str,
    *,
    allow_dir: bool,
    writable: bool,
    is_write: bool,
    allow_local_ui_files: bool = False,
    display_root: str | None = None,
) -> None:
    """Unified security check applied to every mount resolution path."""
    if not target.is_relative_to(root):
        raise MountAccessError(f"Access denied: '{raw_path}' escapes mounted folder.")
    if target != root and is_secret_or_blocked(target, root, allow_local_ui_files=allow_local_ui_files):
        raise MountAccessError(f"Access denied: '{raw_path}' is protected by Unigravity secret blocker.")
    if not allow_dir and target == root:
        raise MountValidationError("Path must point to a file inside the mounted folder.")
    if is_write and not writable:
        shown = display_root or str(root)
        raise MountPermissionError(
            f"Permission denied: Editing is disabled for '{shown}'. Enable editing in Unigravity first."
        )


def safe_resolve(
    rel_path: str,
    workspace_dir: Path,
    *,
    allow_dir: bool = False,
    allow_local_ui_files: bool = False,
) -> Path:
    """Resolve a path strictly inside workspace_dir with secret-file blocking."""
    ws_dir = workspace_dir.resolve()
    target = (ws_dir / rel_path).resolve()
    _enforce_within_root(
        target,
        ws_dir,
        rel_path,
        allow_dir=allow_dir,
        writable=True,
        is_write=False,
        allow_local_ui_files=allow_local_ui_files,
    )
    return target


def resolve_mount_target(
    raw_path: str,
    workspace_dir: Path,
    extra_folders: Sequence[ExtraMount | dict] = (),
    *,
    allow_dir: bool = False,
    is_write: bool = False,
    allow_local_ui_files: bool = False,
) -> tuple[Path, Path, str]:
    """
    Resolve a primary-workspace or extra-mount path through one unified security boundary.
    Returns (resolved_target_path, mount_root_path, canonical_label).
    """
    text = (raw_path or ".").strip()
    ws_dir = workspace_dir.resolve()
    extras = [e if isinstance(e, ExtraMount) else ExtraMount.from_dict(e) for e in extra_folders]

    # 1. Virtual @extra/<id>_<name>/... alias
    if text.startswith("@extra/") or text == "@extra":
        parts = text.split("/", 2)
        if len(parts) < 2 or not parts[1]:
            raise MountValidationError("Specify an @extra/<id>_<name> folder path.")
        mount_key = parts[1]
        sub = parts[2] if len(parts) > 2 else "."
        matched = next(
            (e for e in extras if e.alias == f"@extra/{mount_key}" or str(e.id) == mount_key.split("_", 1)[0]),
            None,
        )
        if not matched:
            raise MountValidationError(f"Unknown extra mounted folder '{mount_key}'.")
        root = Path(matched.path).resolve()
        target = (root / sub).resolve()
        _enforce_within_root(
            target,
            root,
            raw_path,
            allow_dir=allow_dir,
            writable=matched.writable,
            is_write=is_write,
            allow_local_ui_files=allow_local_ui_files,
            display_root=matched.path,
        )
        rel = target.relative_to(root).as_posix()
        label = matched.alias if target == root else f"{matched.alias}/{rel}"
        return target, root, label

    # 2. Explicit absolute path inside primary workspace or any extra mounted folder
    p_cand = Path(text)
    if p_cand.is_absolute():
        target = p_cand.resolve()
        if target.is_relative_to(ws_dir):
            _enforce_within_root(
                target,
                ws_dir,
                raw_path,
                allow_dir=allow_dir,
                writable=True,
                is_write=is_write,
                allow_local_ui_files=allow_local_ui_files,
            )
            rel = "." if target == ws_dir else target.relative_to(ws_dir).as_posix()
            return target, ws_dir, rel

        for e in extras:
            root = Path(e.path).resolve()
            if target.is_relative_to(root):
                _enforce_within_root(
                    target,
                    root,
                    raw_path,
                    allow_dir=allow_dir,
                    writable=e.writable,
                    is_write=is_write,
                    allow_local_ui_files=allow_local_ui_files,
                    display_root=e.path,
                )
                rel = target.relative_to(root).as_posix()
                label = e.alias if target == root else f"{e.alias}/{rel}"
                return target, root, label

        raise MountAccessError(f"Access denied: '{raw_path}' is outside all mounted folders.")

    # 3. Standard relative path inside primary workspace
    target = (ws_dir / text).resolve()
    _enforce_within_root(
        target,
        ws_dir,
        raw_path,
        allow_dir=allow_dir,
        writable=True,
        is_write=is_write,
        allow_local_ui_files=allow_local_ui_files,
    )
    label = "." if target == ws_dir else target.relative_to(ws_dir).as_posix()
    return target, ws_dir, label
