"""Unigravity core layered package (explicit imports for PyInstaller compatibility)."""

from unigravity.errors import (
    UnigravityError,
    MountAccessError,
    MountPermissionError,
    MountValidationError,
    ToolExecutionError,
)
from unigravity.mcp import handle_mcp_message
from unigravity.mounts import (
    BLOCKED_DIR_PARTS,
    BLOCKED_FILE_PATTERNS,
    DIMMED_DIRS,
    IGNORED_DIRS,
    ExtraMount,
    is_secret_or_blocked,
    resolve_mount_target,
    safe_resolve,
    validate_workspace_dir,
)
from unigravity.registry import RegisteredTool, ToolRegistry
from unigravity.tools import MAX_SEARCH_FILE_BYTES, ToolContext, build_default_registry

__all__ = [
    "BLOCKED_DIR_PARTS",
    "BLOCKED_FILE_PATTERNS",
    "DIMMED_DIRS",
    "ExtraMount",
    "UnigravityError",
    "IGNORED_DIRS",
    "MAX_SEARCH_FILE_BYTES",
    "MountAccessError",
    "MountPermissionError",
    "MountValidationError",
    "RegisteredTool",
    "ToolContext",
    "ToolExecutionError",
    "ToolRegistry",
    "build_default_registry",
    "handle_mcp_message",
    "is_secret_or_blocked",
    "resolve_mount_target",
    "safe_resolve",
    "validate_workspace_dir",
]
