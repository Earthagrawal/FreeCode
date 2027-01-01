"""Typed domain exceptions for Unigravity (zero dependencies)."""

from __future__ import annotations


class UnigravityError(Exception):
    """Base error for Unigravity domain operations."""

    http_status: int = 400


class MountValidationError(UnigravityError):
    """Invalid path or target shape (maps to HTTP 400)."""

    http_status: int = 400


class MountAccessError(UnigravityError):
    """Path traversal, outside-mount access, or secret-file block (maps to HTTP 403)."""

    http_status: int = 403


class MountPermissionError(MountAccessError):
    """Write attempted on a read-only extra mounted folder (maps to HTTP 403)."""

    http_status: int = 403


class ToolExecutionError(UnigravityError):
    """Raised when an MCP tool fails during execution."""

    http_status: int = 400
