"""SQLite persistence for Unigravity config, hashed OAuth tokens, backups, and activity logs."""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from unigravity.config import APP_DIR, DB_PATH, DEFAULT_WORKSPACE
from unigravity.errors import UnigravityError
from unigravity.mounts import validate_workspace_dir


@contextmanager
def db_connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def db_get(key: str, default: str = "") -> str:
    try:
        with db_connect() as conn:
            row = conn.execute("SELECT value FROM config WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default
    except sqlite3.Error:
        return default


def db_set(key: str, value: str) -> None:
    with db_connect() as conn:
        conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, value))


def init_db() -> None:
    with db_connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS oauth_tokens (
                token_hash TEXT PRIMARY KEY,
                refresh_hash TEXT,
                scope TEXT NOT NULL,
                expires_at REAL NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS backups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_path TEXT NOT NULL,
                previous_content TEXT,
                action TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS activity_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tool_name TEXT NOT NULL,
                target TEXT,
                status TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS extra_folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT UNIQUE NOT NULL,
                writable INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );
            """
        )
        # Pre-workbench backups have no reliable workspace information.
        if not any(row["name"] == "workspace" for row in conn.execute("PRAGMA table_info(backups)")):
            conn.execute("ALTER TABLE backups ADD COLUMN workspace TEXT")
        env_pin = os.environ.get("MCP_LOGIN_PIN", "").strip().upper()
        if env_pin:
            conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('login_pin', ?)", (env_pin,))
        elif not conn.execute("SELECT value FROM config WHERE key = 'login_pin'").fetchone():
            new_pin = secrets.token_hex(3).upper()
            conn.execute("INSERT INTO config (key, value) VALUES ('login_pin', ?)", (new_pin,))

        if not conn.execute("SELECT value FROM config WHERE key = 'workspace_dir'").fetchone():
            conn.execute("INSERT INTO config (key, value) VALUES ('workspace_dir', ?)", (str(DEFAULT_WORKSPACE),))


def get_login_pin() -> str:
    return db_get("login_pin", "")


def selected_workspace() -> Path | None:
    """The local UI's fallback directory is never an implicit remote grant."""
    if db_get("workspace_closed") == "1":
        return None
    override = os.environ.get("MCP_WORKSPACE_DIR", "").strip()
    raw = override or db_get("workspace_dir")
    try:
        if not Path(raw).is_absolute():
            return None
        root = validate_workspace_dir(raw)
        if root != Path(raw) or (root == APP_DIR and not override and db_get("workspace_explicit") != raw):
            return None
        return root
    except (OSError, RuntimeError, ValueError, UnigravityError):
        return None


def select_workspace(root: Path | None) -> None:
    with db_connect() as conn:
        if root is not None:
            conn.executemany("INSERT OR REPLACE INTO config VALUES (?, ?)",
                             [("workspace_dir", str(root)), ("workspace_explicit", str(root))])
        conn.execute("INSERT OR REPLACE INTO config VALUES ('workspace_closed', ?)", ("0" if root else "1",))


def get_workspace_dir() -> Path:
    env_ws = os.environ.get("MCP_WORKSPACE_DIR", "").strip()
    if env_ws:
        return Path(env_ws).resolve()
    saved = db_get("workspace_dir", str(DEFAULT_WORKSPACE))
    p = Path(saved).resolve()
    return p if p.exists() and p.is_dir() else DEFAULT_WORKSPACE


def get_extra_folders() -> list[dict[str, Any]]:
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT id, path, writable, created_at FROM extra_folders ORDER BY id ASC"
        ).fetchall()
    result = []
    for r in rows:
        p = Path(str(r["path"]))
        result.append({
            "id": int(r["id"]),
            "path": str(p),
            "alias": f"@extra/{int(r['id'])}_{p.name}",
            "writable": bool(r["writable"]),
            "created_at": float(r["created_at"]),
        })
    return result


def sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def store_token(
    access_token: str,
    refresh_token: str,
    scope: str,
    ttl_seconds: int = 86400 * 30,
) -> None:
    now = time.time()
    with db_connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO oauth_tokens "
            "(token_hash, refresh_hash, scope, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                sha256_hex(access_token),
                sha256_hex(refresh_token) if refresh_token else None,
                scope,
                now + ttl_seconds,
                now,
            ),
        )


def is_valid_access_token(token: str) -> bool:
    if not token:
        return False
    token_hash = sha256_hex(token)
    with db_connect() as conn:
        row = conn.execute(
            "SELECT expires_at FROM oauth_tokens WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()
        return bool(row and float(row["expires_at"]) > time.time())


def find_refresh_token(refresh_token: str) -> str | None:
    if not refresh_token:
        return None
    rhash = sha256_hex(refresh_token)
    with db_connect() as conn:
        row = conn.execute(
            "SELECT scope FROM oauth_tokens WHERE refresh_hash = ?",
            (rhash,),
        ).fetchone()
        return str(row["scope"]) if row else None


def save_backup(rel_path: str, previous_content: str | None, action: str, *, workspace: Path | None = None) -> int:
    root = (workspace or get_workspace_dir()).resolve()
    with db_connect() as conn:
        cur = conn.execute(
            "INSERT INTO backups (file_path, previous_content, action, created_at, workspace) VALUES (?, ?, ?, ?, ?)",
            (rel_path, previous_content, action, time.time(), str(root)),
        )
        return int(cur.lastrowid)


def count_mcp_call() -> int | None:
    """Return each onboarding milestone once per installation, across all projects."""
    try:
        with db_connect() as conn:
            row = conn.execute("""
                INSERT INTO config (key, value) VALUES ('memory_tip_calls', '1')
                ON CONFLICT(key) DO UPDATE SET value = value + 1 WHERE CAST(value AS INTEGER) < 100
                RETURNING CAST(value AS INTEGER)
            """).fetchone()
            if row and row[0] in (1, 10, 50, 100):
                return row[0]
    except sqlite3.Error:
        pass  # A tip must never interfere with the tool result.
    return None


def log_activity(tool_name: str, target: str, status: str) -> None:
    try:
        with db_connect() as conn:
            conn.execute(
                "INSERT INTO activity_log (tool_name, target, status, created_at) VALUES (?, ?, ?, ?)",
                (tool_name, target[:180], status, time.time()),
            )
    except sqlite3.Error:
        pass
