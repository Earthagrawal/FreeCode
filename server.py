import asyncio
import base64
import fnmatch
import hashlib
import html
import os
import secrets
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from web_panel import WebPanelManager

# ==============================================================================
# Configuration & Paths (Works both in dev and PyInstaller frozen .exe)
# ==============================================================================
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", str(APP_DIR))).resolve()
else:
    APP_DIR = Path(__file__).resolve().parent
    BUNDLE_DIR = APP_DIR

UI_FILE = BUNDLE_DIR / "ui" / "index.html"
DB_PATH = Path(os.environ.get("HOSTELCODE_DB_PATH", str(APP_DIR / "hostelcode.db"))).resolve()
DEFAULT_WORKSPACE = Path(os.environ.get("MCP_WORKSPACE_DIR", str(APP_DIR))).resolve()
PORT = int(os.environ.get("MCP_PORT", "8766"))

IGNORED_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".pip-cache", "tsnet-state", "web_panel_profile", "ide_webview_profile"}
DIMMED_DIRS = IGNORED_DIRS | {"build", "dist"}
BLOCKED_DIR_PARTS = {"tsnet-state", ".git", "web_panel_profile", "ide_webview_profile"}
BLOCKED_FILE_PATTERNS = (".env", ".env.*", "*.key", "*.pem", "hostelcode.db", "hostelcode.db-*")
MAX_SEARCH_FILE_BYTES = 512 * 1024  # 512 KB cap per file during search_code
MAX_PREVIEW_BYTES = 1024 * 1024  # 1 MB cap for center code viewer

# Short-lived OAuth auth codes & dynamic client registrations
REGISTERED_CLIENTS: dict[str, dict[str, Any]] = {}
AUTH_CODES: dict[str, dict[str, Any]] = {}


# ==============================================================================
# SQLite Persistence (SHA-256 Hashed OAuth Tokens, Persistent PIN, Backups, Logs)
# ==============================================================================
def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def db_get(key: str, default: str = "") -> str:
    with db_connect() as conn:
        row = conn.execute("SELECT value FROM config WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default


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
        env_pin = os.environ.get("MCP_LOGIN_PIN", "").strip().upper()
        if env_pin:
            conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('login_pin', ?)", (env_pin,))
        else:
            row = conn.execute("SELECT value FROM config WHERE key = 'login_pin'").fetchone()
            if not row:
                new_pin = secrets.token_hex(3).upper()
                conn.execute("INSERT INTO config (key, value) VALUES ('login_pin', ?)", (new_pin,))

        ws_row = conn.execute("SELECT value FROM config WHERE key = 'workspace_dir'").fetchone()
        if not ws_row:
            conn.execute("INSERT INTO config (key, value) VALUES ('workspace_dir', ?)", (str(DEFAULT_WORKSPACE),))


def get_login_pin() -> str:
    return db_get("login_pin", "")


def get_workspace_dir() -> Path:
    env_ws = os.environ.get("MCP_WORKSPACE_DIR", "").strip()
    if env_ws:
        return Path(env_ws).resolve()
    saved = db_get("workspace_dir", str(DEFAULT_WORKSPACE))
    p = Path(saved).resolve()
    return p if p.exists() and p.is_dir() else DEFAULT_WORKSPACE


def validate_workspace_dir(raw_path: str) -> Path:
    """Block root drives (C:\\, D:\\, /), Windows system folders, and user home root."""
    p = Path(raw_path).resolve()
    if not p.exists() or not p.is_dir():
        raise ValueError("Selected path does not exist or is not a folder.")
    if p == p.parent:
        raise ValueError("Root drives (like C:\\ or D:\\) cannot be mounted for safety.")

    home = Path.home().resolve()
    if p == home:
        raise ValueError("Your entire home folder cannot be mounted. Pick a specific project folder.")

    blocked_windows = {
        Path("C:/Windows").resolve(),
        Path("C:/Program Files").resolve(),
        Path("C:/Program Files (x86)").resolve(),
        Path("C:/Users").resolve(),
    }
    for b in blocked_windows:
        if p == b or (os.name == "nt" and str(p).lower() == str(b).lower()):
            raise ValueError(f"System folder '{p}' is blocked for safety.")
    return p


def sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def store_token(access_token: str, refresh_token: str, scope: str, ttl_seconds: int = 86400 * 30) -> None:
    now = time.time()
    with db_connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO oauth_tokens (token_hash, refresh_hash, scope, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
            (sha256_hex(access_token), sha256_hex(refresh_token) if refresh_token else None, scope, now + ttl_seconds, now),
        )


def is_valid_access_token(token: str) -> bool:
    if not token:
        return False
    token_hash = sha256_hex(token)
    with db_connect() as conn:
        row = conn.execute("SELECT expires_at FROM oauth_tokens WHERE token_hash = ?", (token_hash,)).fetchone()
        return bool(row and float(row["expires_at"]) > time.time())


def find_refresh_token(refresh_token: str) -> str | None:
    if not refresh_token:
        return None
    rhash = sha256_hex(refresh_token)
    with db_connect() as conn:
        row = conn.execute("SELECT scope FROM oauth_tokens WHERE refresh_hash = ?", (rhash,)).fetchone()
        return str(row["scope"]) if row else None


def save_backup(rel_path: str, previous_content: str | None, action: str) -> int:
    with db_connect() as conn:
        cur = conn.execute(
            "INSERT INTO backups (file_path, previous_content, action, created_at) VALUES (?, ?, ?, ?)",
            (rel_path, previous_content, action, time.time()),
        )
        return int(cur.lastrowid)


def log_activity(tool_name: str, target: str, status: str) -> None:
    try:
        with db_connect() as conn:
            conn.execute(
                "INSERT INTO activity_log (tool_name, target, status, created_at) VALUES (?, ?, ?, ?)",
                (tool_name, target[:180], status, time.time()),
            )
    except Exception:
        pass


# Global shutdown callback hook (registered by desktop launcher if running under it)
SHUTDOWN_CALLBACK = None


def register_shutdown_callback(cb) -> None:
    global SHUTDOWN_CALLBACK
    SHUTDOWN_CALLBACK = cb


def terminate_system_processes() -> None:
    """Terminate the tunnel process, web companion, and self."""
    try:
        web_panel_manager.close_all()
    except Exception:
        pass
    # Kill unigravity-tunnel if running on Windows
    if os.name == "nt":
        try:
            import subprocess
            subprocess.run(
                ["taskkill", "/F", "/IM", "unigravity-tunnel.exe"],
                capture_output=True,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
        except Exception:
            pass

    # Call desktop launcher shutdown callback if present
    if SHUTDOWN_CALLBACK:
        try:
            SHUTDOWN_CALLBACK()
        except Exception:
            pass

    # Exit process
    try:
        os._exit(0)
    except Exception:
        sys.exit(0)


init_db()
web_panel_manager = WebPanelManager(APP_DIR / "web_panel_profile", db_get, db_set)
app = FastAPI(title="HostelCode Local MCP Server")


# ==============================================================================
# Security & Path Helpers (Localhost Guard + Traversal + Secret-File Blocker)
# ==============================================================================
def require_localhost(request: Request) -> None:
    """Block public Tailscale Funnel callers from accessing local UI or control APIs."""
    client_host = request.client.host if request.client else ""
    if "x-forwarded-host" in request.headers or client_host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="Localhost access only.")


def get_base_url(request: Request) -> str:
    """Resolve the public HTTPS base URL when behind Tailscale Funnel or reverse proxy."""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", f"127.0.0.1:{PORT}"))
    return f"{proto}://{host}"


def is_secret_or_blocked(target: Path, ws_dir: Path) -> bool:
    """Block reads/writes/searches on .env*, *.key, *.pem, tsnet-state, and internal DB."""
    try:
        rel_parts = target.relative_to(ws_dir).parts
    except ValueError:
        return True

    for part in rel_parts:
        low = part.lower()
        if low in BLOCKED_DIR_PARTS:
            return True
        if any(fnmatch.fnmatch(low, pat) for pat in BLOCKED_FILE_PATTERNS):
            return True
    return False


def safe_resolve(rel_path: str, *, allow_dir: bool = False) -> Path:
    """Prevent path traversal outside workspace and block secret files/folders."""
    ws_dir = get_workspace_dir()
    target = (ws_dir / rel_path).resolve()
    if not target.is_relative_to(ws_dir):
        raise ValueError(f"Access denied: {rel_path} is outside {ws_dir}")
    if target != ws_dir and is_secret_or_blocked(target, ws_dir):
        raise ValueError(f"Access denied: '{rel_path}' is protected by HostelCode secret blocker.")
    if not allow_dir and target == ws_dir:
        raise ValueError("Path must point to a file inside the workspace.")
    return target


def get_extra_folders() -> list[dict[str, Any]]:
    with db_connect() as conn:
        rows = conn.execute("SELECT id, path, writable, created_at FROM extra_folders ORDER BY id ASC").fetchall()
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


def resolve_mount_target(raw_path: str, *, allow_dir: bool = False, is_write: bool = False) -> tuple[Path, Path, str]:
    """Resolve primary workspace or extra folder path with read/write permission checks."""
    text = (raw_path or ".").strip()
    ws_dir = get_workspace_dir()
    extras = get_extra_folders()

    # 1. Virtual @extra/<id>_<name>/... alias
    if text.startswith("@extra/") or text == "@extra":
        parts = text.split("/", 2)
        if len(parts) < 2 or not parts[1]:
            raise ValueError("Specify an @extra/<id>_<name> folder path.")
        mount_key = parts[1]
        sub = parts[2] if len(parts) > 2 else "."
        matched = next((e for e in extras if e["alias"] == f"@extra/{mount_key}" or str(e["id"]) == mount_key.split("_", 1)[0]), None)
        if not matched:
            raise ValueError(f"Unknown extra mounted folder '{mount_key}'.")
        root = Path(matched["path"]).resolve()
        target = (root / sub).resolve()
        if not target.is_relative_to(root):
            raise ValueError(f"Access denied: '{raw_path}' escapes mounted folder.")
        if target != root and is_secret_or_blocked(target, root):
            raise ValueError(f"Access denied: '{raw_path}' is protected by HostelCode secret blocker.")
        if not allow_dir and target == root:
            raise ValueError("Path must point to a file inside the mounted folder.")
        if is_write and not matched["writable"]:
            raise ValueError(f"Permission denied: Editing is disabled for '{matched['path']}'. Enable editing in HostelCode first.")
        rel = target.relative_to(root).as_posix()
        label = matched["alias"] if target == root else f"{matched['alias']}/{rel}"
        return target, root, label

    # 2. Explicit absolute path inside primary workspace or any mounted extra folder
    p_cand = Path(text)
    if p_cand.is_absolute():
        target = p_cand.resolve()
        if target.is_relative_to(ws_dir):
            if target != ws_dir and is_secret_or_blocked(target, ws_dir):
                raise ValueError(f"Access denied: '{raw_path}' is protected by HostelCode secret blocker.")
            if not allow_dir and target == ws_dir:
                raise ValueError("Path must point to a file inside the workspace.")
            rel = "." if target == ws_dir else target.relative_to(ws_dir).as_posix()
            return target, ws_dir, rel
        for e in extras:
            root = Path(e["path"]).resolve()
            if target.is_relative_to(root):
                if target != root and is_secret_or_blocked(target, root):
                    raise ValueError(f"Access denied: '{raw_path}' is protected by HostelCode secret blocker.")
                if not allow_dir and target == root:
                    raise ValueError("Path must point to a file inside the mounted folder.")
                if is_write and not e["writable"]:
                    raise ValueError(f"Permission denied: Editing is disabled for '{e['path']}'. Enable editing in HostelCode first.")
                rel = target.relative_to(root).as_posix()
                label = e["alias"] if target == root else f"{e['alias']}/{rel}"
                return target, root, label
        raise ValueError(f"Access denied: '{raw_path}' is outside all mounted folders.")

    # 3. Standard relative path in primary workspace
    target = safe_resolve(text, allow_dir=allow_dir)
    label = "." if target == ws_dir else target.relative_to(ws_dir).as_posix()
    return target, ws_dir, label


async def read_form_body(request: Request) -> dict[str, str]:
    """Parse application/x-www-form-urlencoded body without requiring python-multipart."""
    raw = (await request.body()).decode("utf-8")
    parsed = parse_qs(raw, keep_blank_values=True)
    return {k: v[0] if v else "" for k, v in parsed.items()}


def _open_native_folder_dialog(initial_dir: str) -> str:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    selected = filedialog.askdirectory(initialdir=initial_dir, title="Select HostelCode Project Folder")
    root.destroy()
    return selected or ""


# ==============================================================================
# 1. Health Check, Minimal Dashboard UI & Localhost-Only Control APIs
# ==============================================================================
@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "app": "HostelCode", "workspace": str(get_workspace_dir())}


@app.get("/ui", response_class=HTMLResponse)
async def dashboard_ui(request: Request) -> HTMLResponse:
    require_localhost(request)
    if not UI_FILE.exists():
        return HTMLResponse("<h3>HostelCode UI file (ui/index.html) not found.</h3>", status_code=404)
    return HTMLResponse(UI_FILE.read_text(encoding="utf-8"))


@app.get("/api/status")
async def api_status(request: Request) -> dict[str, Any]:
    require_localhost(request)
    return {
        "app": "HostelCode",
        "workspace": str(get_workspace_dir()),
        "login_pin": get_login_pin(),
        "port": PORT,
        "public_url": db_get("public_url", ""),
        "tunnel_live": db_get("tunnel_live", "0") == "1",
    }


@app.post("/api/workspace")
async def api_set_workspace(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    raw_path = str(body.get("path", "")).strip()
    try:
        valid = validate_workspace_dir(raw_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db_set("workspace_dir", str(valid))
    log_activity("workspace_switch", str(valid), "ok")
    return {"status": "ok", "workspace": str(valid)}


@app.post("/api/pick-folder")
async def api_pick_folder(request: Request) -> dict[str, Any]:
    require_localhost(request)
    current = str(get_workspace_dir())
    selected = await asyncio.to_thread(_open_native_folder_dialog, current)
    if not selected:
        return {"status": "cancelled", "workspace": current}
    try:
        valid = validate_workspace_dir(selected)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db_set("workspace_dir", str(valid))
    log_activity("workspace_switch", str(valid), "ok")
    return {"status": "ok", "workspace": str(valid)}


@app.post("/api/pin/rotate")
async def api_rotate_pin(request: Request) -> dict[str, Any]:
    require_localhost(request)
    new_pin = secrets.token_hex(3).upper()
    db_set("login_pin", new_pin)
    return {"status": "ok", "login_pin": new_pin}


@app.post("/api/shutdown")
async def api_shutdown(request: Request) -> dict[str, Any]:
    require_localhost(request)
    db_set("tunnel_live", "0")
    log_activity("system_shutdown", "all_processes", "terminated")

    def _do_shutdown() -> None:
        time.sleep(0.4)
        terminate_system_processes()

    import threading
    threading.Thread(target=_do_shutdown, daemon=True).start()
    return {"status": "ok", "message": "HostelCode is shutting down entirely."}


@app.post("/api/health-check")
async def api_health_check(request: Request) -> dict[str, Any]:
    require_localhost(request)
    public_url = db_get("public_url", "")
    if not public_url:
        return {"ok": False, "message": "No public .ts.net URL detected yet. Launch via start_hostelcode.bat."}
    health_url = public_url.removesuffix("/mcp") + "/health"

    def _ping() -> tuple[bool, str]:
        try:
            with urllib.request.urlopen(health_url, timeout=8) as resp:
                if resp.status == 200:
                    return True, f"Live & Reachable ({health_url})"
                return False, f"Tunnel returned HTTP {resp.status}"
        except Exception as exc:
            return False, f"Unreachable: {exc}"

    ok, msg = await asyncio.to_thread(_ping)
    db_set("tunnel_live", "1" if ok else "0")
    return {"ok": ok, "message": msg}


@app.get("/api/backups")
async def list_backups(request: Request) -> list[dict[str, Any]]:
    require_localhost(request)
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT id, file_path, action, created_at FROM backups ORDER BY id DESC LIMIT 30"
        ).fetchall()
        return [dict(r) for r in rows]


@app.post("/api/undo/{backup_id}")
async def undo_backup(backup_id: int, request: Request) -> dict[str, Any]:
    require_localhost(request)
    with db_connect() as conn:
        row = conn.execute(
            "SELECT id, file_path, previous_content, action FROM backups WHERE id = ?", (backup_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Backup not found")

    try:
        target, _root, _label = resolve_mount_target(str(row["file_path"]), is_write=True)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if row["previous_content"] is None:
        if target.exists():
            target.unlink()
        log_activity("undo", str(row["file_path"]), "reverted")
        return {"status": "reverted", "detail": f"Removed created file {row['file_path']}"}

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(row["previous_content"]), encoding="utf-8")
    log_activity("undo", str(row["file_path"]), "reverted")
    return {"status": "reverted", "detail": f"Restored {row['file_path']} from backup #{backup_id}"}


@app.get("/api/activity")
async def list_activity(request: Request) -> list[dict[str, Any]]:
    require_localhost(request)
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT id, tool_name, target, status, created_at FROM activity_log ORDER BY id DESC LIMIT 40"
        ).fetchall()
        return [dict(r) for r in rows]


LANG_BY_EXT = {
    ".py": "python", ".go": "go", ".js": "javascript", ".mjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".jsx": "javascript",
    ".html": "html", ".htm": "html", ".css": "css", ".json": "json",
    ".md": "markdown", ".ps1": "powershell", ".bat": "batch", ".sh": "shell",
    ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".sql": "sql",
    ".txt": "text", ".spec": "python", ".mod": "go", ".sum": "text",
}


def _resolve_ui_target(rel_path: str, *, allow_dir: bool = False) -> Path:
    try:
        return safe_resolve(rel_path, allow_dir=allow_dir)
    except ValueError as exc:
        msg = str(exc)
        status = 403 if "Access denied" in msg else 400
        raise HTTPException(status_code=status, detail=msg) from exc


@app.get("/api/tree")
async def api_tree(request: Request, path: str = ".") -> dict[str, Any]:
    require_localhost(request)
    ws_dir = get_workspace_dir()
    target = _resolve_ui_target(path or ".", allow_dir=True)
    if not target.is_dir():
        raise HTTPException(status_code=400, detail="Path is not a directory.")

    entries = []
    try:
        children = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Cannot read directory: {exc}") from exc

    for p in children[:500]:
        rel = p.relative_to(ws_dir).as_posix()
        is_dir = p.is_dir()
        dimmed = (p.name in DIMMED_DIRS) or p.name.startswith(".")
        protected = is_secret_or_blocked(p, ws_dir)
        size = 0
        if not is_dir:
            try:
                size = p.stat().st_size
            except OSError:
                pass
        entries.append({
            "name": p.name,
            "path": rel,
            "type": "dir" if is_dir else "file",
            "size": size,
            "dimmed": dimmed,
            "protected": protected,
        })
    rel_dir = "." if target == ws_dir else target.relative_to(ws_dir).as_posix()
    return {"path": rel_dir, "entries": entries}


@app.get("/api/file")
async def api_read_file(request: Request, path: str) -> dict[str, Any]:
    require_localhost(request)
    try:
        target, _root, rel = resolve_mount_target(path, is_write=False)
    except ValueError as exc:
        msg = str(exc)
        status = 403 if ("Access denied" in msg or "Permission denied" in msg) else 400
        raise HTTPException(status_code=status, detail=msg) from exc
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found.")
    lang = LANG_BY_EXT.get(target.suffix.lower(), "text")
    size = target.stat().st_size
    if size > MAX_PREVIEW_BYTES:
        return {"path": rel, "name": target.name, "language": lang, "size": size, "binary": False, "too_large": True, "content": ""}

    raw = target.read_bytes()
    if b"\x00" in raw:
        return {"path": rel, "name": target.name, "language": lang, "size": size, "binary": True, "too_large": False, "content": ""}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {"path": rel, "name": target.name, "language": lang, "size": size, "binary": True, "too_large": False, "content": ""}

    return {"path": rel, "name": target.name, "language": lang, "size": size, "binary": False, "too_large": False, "content": text}


@app.post("/api/file/create")
async def api_create_file(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    rel_path = str(body.get("path", "")).strip().lstrip("/\\")
    if not rel_path:
        raise HTTPException(status_code=400, detail="File path cannot be empty.")
    target = _resolve_ui_target(rel_path)
    if target.exists():
        raise HTTPException(status_code=409, detail=f"'{rel_path}' already exists.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("", encoding="utf-8")
    rel = target.relative_to(get_workspace_dir()).as_posix()
    return {"status": "ok", "path": rel}


@app.post("/api/file/save")
async def api_save_file(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    raw_path = str(body.get("path", "")).strip()
    if not raw_path:
        raise HTTPException(status_code=400, detail="File path cannot be empty.")
    if "content" not in body or body["content"] is None:
        raise HTTPException(status_code=400, detail="Content is required.")
    content = str(body["content"])
    if len(content.encode("utf-8")) > MAX_PREVIEW_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 1 MB edit limit.")
    try:
        target, _root, rel = resolve_mount_target(raw_path, is_write=True)
    except ValueError as exc:
        msg = str(exc)
        status = 403 if ("Access denied" in msg or "Permission denied" in msg) else 400
        raise HTTPException(status_code=status, detail=msg) from exc
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found.")
    try:
        prev_content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="Binary files cannot be edited.") from exc
    if prev_content != content:
        save_backup(rel, prev_content, "manual_edit")
        target.write_text(content, encoding="utf-8")
        log_activity("ui_edit_file", rel, "ok")
    return {"status": "ok", "path": rel, "size": len(content.encode("utf-8"))}


@app.post("/api/folder/create")
async def api_create_folder(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    rel_path = str(body.get("path", "")).strip().lstrip("/\\")
    if not rel_path or rel_path == ".":
        raise HTTPException(status_code=400, detail="Folder path cannot be empty.")
    target = _resolve_ui_target(rel_path, allow_dir=True)
    if target.exists():
        raise HTTPException(status_code=409, detail=f"'{rel_path}' already exists.")
    target.mkdir(parents=True, exist_ok=False)
    rel = target.relative_to(get_workspace_dir()).as_posix()
    return {"status": "ok", "path": rel}


# --- Extra Mounted Folders APIs (Read-only by default, per-folder Enable Editing) ---
@app.get("/api/extra-folders")
async def api_list_extra_folders(request: Request) -> dict[str, Any]:
    require_localhost(request)
    return {"folders": get_extra_folders()}


@app.post("/api/extra-folders/add")
async def api_add_extra_folder(request: Request) -> dict[str, Any]:
    require_localhost(request)
    selected = ""
    raw_body = await request.body()
    if raw_body:
        try:
            body = await request.json()
            selected = str(body.get("path", "")).strip()
        except Exception:
            selected = ""
    if not selected:
        selected = await asyncio.to_thread(_open_native_folder_dialog, str(get_workspace_dir()))
        if not selected:
            return {"status": "cancelled", "folders": get_extra_folders()}
    try:
        valid = validate_workspace_dir(selected)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if valid == get_workspace_dir():
        raise HTTPException(status_code=400, detail="This folder is already your primary mounted workspace.")

    with db_connect() as conn:
        exists = conn.execute("SELECT id FROM extra_folders WHERE path = ?", (str(valid),)).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="Folder is already added.")
        conn.execute(
            "INSERT INTO extra_folders (path, writable, created_at) VALUES (?, 0, ?)",
            (str(valid), time.time()),
        )
    log_activity("extra_folder_add", str(valid), "ok")
    return {"status": "ok", "folders": get_extra_folders()}


@app.post("/api/extra-folders/toggle-edit")
async def api_toggle_extra_folder_edit(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    folder_path = str(body.get("path", "")).strip()
    with db_connect() as conn:
        row = conn.execute("SELECT id, writable FROM extra_folders WHERE path = ?", (folder_path,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Extra folder not found.")
        next_val = 0 if int(row["writable"]) else 1
        conn.execute("UPDATE extra_folders SET writable = ? WHERE id = ?", (next_val, int(row["id"])))
    log_activity("extra_folder_edit_toggle", f"{folder_path} -> {'on' if next_val else 'off'}", "ok")
    return {"status": "ok", "writable": bool(next_val), "folders": get_extra_folders()}


@app.post("/api/extra-folders/remove")
async def api_remove_extra_folder(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    folder_path = str(body.get("path", "")).strip()
    with db_connect() as conn:
        conn.execute("DELETE FROM extra_folders WHERE path = ?", (folder_path,))
    log_activity("extra_folder_remove", folder_path, "ok")
    return {"status": "ok", "folders": get_extra_folders()}


# --- Right Panel Native Companion Web Browser APIs ---
def _web_panel_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/web-panel/state")
async def api_web_panel_state(request: Request) -> dict[str, Any]:
    require_localhost(request)
    return web_panel_manager.get_state()


@app.post("/api/web-panel/settings")
async def api_web_panel_settings(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    cfg = _web_panel_call(web_panel_manager.update_settings, body)
    return {"status": "ok", "settings": cfg, "state": web_panel_manager.get_state()}


@app.post("/api/web-panel/tabs/open")
async def api_web_panel_open_tab(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    raw_url = str(body.get("url", "")).strip() or web_panel_manager.get_settings()["default_url"]
    launch = bool(body.get("launch", True))
    state = await asyncio.to_thread(_web_panel_call, web_panel_manager.open_tab, raw_url, launch=launch)
    return {"status": "ok", "state": state}


@app.post("/api/web-panel/tabs/activate")
async def api_web_panel_activate_tab(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    tab_id = str(body.get("id", ""))
    state = await asyncio.to_thread(_web_panel_call, web_panel_manager.activate_tab, tab_id)
    return {"status": "ok", "state": state}


@app.post("/api/web-panel/tabs/close")
async def api_web_panel_close_tab(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    tab_id = str(body.get("id", ""))
    state = await asyncio.to_thread(_web_panel_call, web_panel_manager.close_tab, tab_id)
    return {"status": "ok", "state": state}


@app.post("/api/web-panel/navigate")
async def api_web_panel_navigate(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    raw_url = str(body.get("url", "")).strip()
    state = await asyncio.to_thread(_web_panel_call, web_panel_manager.navigate_active, raw_url)
    return {"status": "ok", "state": state}


@app.post("/api/web-panel/launch")
async def api_web_panel_launch(request: Request) -> dict[str, Any]:
    require_localhost(request)
    state = web_panel_manager.get_state()
    active = next((t for t in state["tabs"] if t["id"] == state["active_tab_id"]), state["tabs"][0])
    await asyncio.to_thread(_web_panel_call, web_panel_manager.launch_or_navigate, active["url"])
    return {"status": "ok", "state": web_panel_manager.get_state()}


@app.post("/api/web-panel/bounds")
async def api_web_panel_bounds(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    return await asyncio.to_thread(
        web_panel_manager.update_bounds,
        int(body.get("x", 0)),
        int(body.get("y", 0)),
        int(body.get("w", 400)),
        int(body.get("h", 500)),
        int(body.get("vx", 0)),
        int(body.get("vy", 0)),
        int(body.get("iw", 0)),
        int(body.get("ih", 0)),
    )


@app.post("/api/web-panel/visibility")
async def api_web_panel_visibility(request: Request) -> dict[str, Any]:
    require_localhost(request)
    body = await request.json()
    await asyncio.to_thread(web_panel_manager.set_visibility, bool(body.get("visible", True)))
    return {"status": "ok", "visible": web_panel_manager.visible}


@app.post("/api/web-panel/close-browser")
async def api_web_panel_close_browser(request: Request) -> dict[str, Any]:
    require_localhost(request)
    await asyncio.to_thread(web_panel_manager.close_all)
    return {"status": "ok", "state": web_panel_manager.get_state()}


# ==============================================================================
# 2. OAuth 2.1 Discovery & Dynamic Client Registration (RFC 9728 / 8414 / 7591)
# ==============================================================================
@app.get("/.well-known/oauth-protected-resource")
@app.get("/.well-known/oauth-protected-resource/mcp")
async def oauth_protected_resource(request: Request) -> dict[str, Any]:
    base = get_base_url(request)
    return {
        "resource": f"{base}/mcp",
        "authorization_servers": [base],
        "scopes_supported": ["mcp:tools"],
        "bearer_methods_supported": ["header"],
    }


@app.get("/.well-known/oauth-authorization-server")
@app.get("/.well-known/openid-configuration")
async def oauth_authorization_server(request: Request) -> dict[str, Any]:
    base = get_base_url(request)
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
        "scopes_supported": ["mcp:tools"],
    }


@app.post("/oauth/register")
async def oauth_register(request: Request) -> JSONResponse:
    body = await request.json()
    client_id = f"mcp-client-{secrets.token_urlsafe(8)}"
    REGISTERED_CLIENTS[client_id] = {
        "client_id": client_id,
        "redirect_uris": body.get("redirect_uris", []),
        "client_name": body.get("client_name", "AI Client"),
    }
    return JSONResponse(
        status_code=201,
        content={
            "client_id": client_id,
            "client_id_issued_at": int(time.time()),
            "redirect_uris": body.get("redirect_uris", []),
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )


@app.get("/oauth/authorize", response_class=HTMLResponse)
async def oauth_authorize_page(
    client_id: str,
    redirect_uri: str,
    response_type: str = "code",
    state: str = "",
    code_challenge: str = "",
    code_challenge_method: str = "S256",
    scope: str = "mcp:tools",
) -> HTMLResponse:
    ws_dir = get_workspace_dir()
    page = f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Authorize HostelCode Access</title>
  <style>
    body {{ font-family: system-ui, sans-serif; max-width: 420px; margin: 60px auto; padding: 24px; background: #0B0D11; color: #F1F5F9; }}
    .box {{ background: #12161E; border: 1px solid #232A38; border-radius: 12px; padding: 24px; }}
    h2 {{ margin-top: 0; font-size: 20px; }}
    code {{ background: #171C26; padding: 2px 6px; border-radius: 4px; font-size: 13px; color: #93C5FD; }}
    input {{ width: 100%; box-sizing: border-box; padding: 10px; margin: 10px 0 16px; border: 1px solid #323C4F; border-radius: 6px; font-size: 16px; background: #0B0D11; color: #F1F5F9; }}
    button {{ width: 100%; padding: 11px; background: #3B82F6; color: #fff; border: 0; border-radius: 7px; font-size: 15px; font-weight: 600; cursor: pointer; }}
  </style>
</head>
<body>
  <div class="box">
    <h2>Connect AI to HostelCode</h2>
    <p>Workspace: <code>{html.escape(str(ws_dir))}</code></p>
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="client_id" value="{html.escape(client_id)}" />
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}" />
      <input type="hidden" name="state" value="{html.escape(state)}" />
      <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}" />
      <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}" />
      <input type="hidden" name="scope" value="{html.escape(scope)}" />
      <label for="pin">Enter your HostelCode PIN:</label>
      <input id="pin" name="pin" type="text" placeholder="e.g. A1B2C3" required autofocus />
      <button type="submit">Approve Access</button>
    </form>
  </div>
</body>
</html>"""
    return HTMLResponse(page)


@app.post("/oauth/authorize")
async def oauth_authorize_submit(request: Request):
    form = await read_form_body(request)
    client_id = form.get("client_id", "")
    redirect_uri = form.get("redirect_uri", "")
    state = form.get("state", "")
    code_challenge = form.get("code_challenge", "")
    code_challenge_method = form.get("code_challenge_method", "S256")
    scope = form.get("scope", "mcp:tools")
    pin = form.get("pin", "")

    if pin.strip().upper() != get_login_pin():
        return HTMLResponse("<h3>Invalid PIN. Check your HostelCode dashboard and go back.</h3>", status_code=403)

    code = secrets.token_urlsafe(24)
    AUTH_CODES[code] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "scope": scope,
        "expires_at": time.time() + 300,
    }
    sep = "&" if "?" in redirect_uri else "?"
    params = {"code": code}
    if state:
        params["state"] = state
    target_url = redirect_uri + sep + urlencode(params)
    return HTMLResponse(
        content=f'<meta http-equiv="refresh" content="0;url={html.escape(target_url)}">',
        status_code=302,
        headers={"Location": target_url},
    )


@app.post("/oauth/token")
async def oauth_token(request: Request) -> JSONResponse:
    form = await read_form_body(request)
    grant_type = form.get("grant_type")

    if grant_type == "authorization_code":
        code = form.get("code", "")
        code_verifier = form.get("code_verifier", "")
        record = AUTH_CODES.pop(code, None)
        if not record or record["expires_at"] < time.time():
            raise HTTPException(status_code=400, detail="invalid_grant")

        if record["code_challenge"]:
            digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
            computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            if computed != record["code_challenge"]:
                raise HTTPException(status_code=400, detail="invalid_pkce_verifier")

        access_token = secrets.token_urlsafe(32)
        refresh_token = secrets.token_urlsafe(32)
        store_token(access_token, refresh_token, record["scope"])
        return JSONResponse(
            {
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": 86400 * 30,
                "refresh_token": refresh_token,
                "scope": record["scope"],
            }
        )

    if grant_type == "refresh_token":
        old_refresh = form.get("refresh_token", "")
        scope = find_refresh_token(old_refresh)
        if not scope:
            raise HTTPException(status_code=400, detail="invalid_grant")
        access_token = secrets.token_urlsafe(32)
        new_refresh = secrets.token_urlsafe(32)
        store_token(access_token, new_refresh, scope)
        return JSONResponse(
            {
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": 86400 * 30,
                "refresh_token": new_refresh,
                "scope": scope,
            }
        )

    raise HTTPException(status_code=400, detail="unsupported_grant_type")


# ==============================================================================
# 3. MCP Tools & Streamable HTTP Endpoint (/mcp)
# ==============================================================================
TOOLS = [
    {
        "name": "list_files",
        "description": "List files and folders inside the mounted workspace and any extra mounted folders (secret files are hidden).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative directory path or @extra/<id>_<name> alias (default '.')", "default": "."}
            },
        },
    },
    {
        "name": "read_file",
        "description": "Read a text file from the mounted workspace or extra mounted folders (blocks .env*, *.key, *.pem, tsnet-state, web_panel_profile).",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Relative file path or @extra/... path"}},
            "required": ["path"],
        },
    },
    {
        "name": "search_code",
        "description": "Search for a text string across mounted folders, returning matching file paths and line numbers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Text to search for"},
                "path": {"type": "string", "description": "Relative folder or @extra/... folder to search inside (default '.')", "default": "."},
                "case_sensitive": {"type": "boolean", "description": "Match exact case (default false)", "default": False},
                "max_results": {"type": "integer", "description": "Maximum matching lines to return (default 50)", "default": 50},
            },
            "required": ["query"],
        },
    },
    {
        "name": "create_file",
        "description": "Create a new text file inside the workspace (or an extra folder with editing enabled). Set overwrite=true to replace an existing file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path or @extra/... path to create"},
                "content": {"type": "string", "description": "UTF-8 text content to write"},
                "overwrite": {"type": "boolean", "description": "Allow overwriting if file already exists (default false)", "default": False},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace an exact text block inside an existing workspace file (or an extra folder with editing enabled; auto-saves a backup first).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path or @extra/... path"},
                "old_text": {"type": "string", "description": "Exact text to find"},
                "new_text": {"type": "string", "description": "Replacement text"},
            },
            "required": ["path", "old_text", "new_text"],
        },
    },
]


def _search_root(root: Path, mount_root: Path, prefix: str, needle: str, case_sensitive: bool, max_results: int, matches: list[str]) -> bool:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS and d.lower() not in BLOCKED_DIR_PARTS)
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if is_secret_or_blocked(fpath, mount_root):
                continue
            try:
                if fpath.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                text = fpath.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            rel = fpath.relative_to(mount_root).as_posix()
            display = f"{prefix}/{rel}" if prefix else rel
            for idx, line in enumerate(text.splitlines(), start=1):
                hay = line if case_sensitive else line.lower()
                if needle in hay:
                    matches.append(f"{display}:{idx}: {line.strip()[:160]}")
                    if len(matches) >= max_results:
                        return True
    return False


def run_tool(name: str, args: dict[str, Any]) -> str:
    ws_dir = get_workspace_dir()

    if name == "list_files":
        raw = args.get("path", ".")
        target, mount_root, _ = resolve_mount_target(raw, allow_dir=True, is_write=False)
        if not target.is_dir():
            return f"Not a directory: {raw}"
        items = []
        for p in sorted(target.iterdir(), key=lambda x: x.name.lower()):
            if p.name in IGNORED_DIRS or is_secret_or_blocked(p, mount_root):
                continue
            items.append(p.name + ("/" if p.is_dir() else ""))
        if raw.strip() in ("", "."):
            for e in get_extra_folders():
                mode = "editable" if e["writable"] else "read-only"
                items.append(f"{e['alias']}/ [{mode}] ({e['path']})")
        return "\n".join(items[:200]) or "(empty directory)"

    if name == "read_file":
        target, _root, _ = resolve_mount_target(args["path"], is_write=False)
        return target.read_text(encoding="utf-8")

    if name == "search_code":
        query = str(args["query"])
        if not query:
            raise ValueError("query cannot be empty")
        raw_path = args.get("path", ".")
        root, mount_root, label = resolve_mount_target(raw_path, allow_dir=True, is_write=False)
        case_sensitive = bool(args.get("case_sensitive", False))
        max_results = max(1, min(int(args.get("max_results", 50)), 200))
        needle = query if case_sensitive else query.lower()

        matches: list[str] = []
        prefix = label.split("/", 2)[:2]
        extra_prefix = "/".join(prefix) if label.startswith("@extra/") else ""
        capped = _search_root(root, mount_root, extra_prefix, needle, case_sensitive, max_results, matches)
        if not capped and raw_path.strip() in ("", "."):
            for e in get_extra_folders():
                ep = Path(e["path"]).resolve()
                if ep.exists() and ep.is_dir():
                    if _search_root(ep, ep, e["alias"], needle, case_sensitive, max_results, matches):
                        capped = True
                        break
        if capped:
            return "\n".join(matches) + f"\n... (capped at {max_results} matches)"
        return "\n".join(matches) or f"No matches found for '{query}'."

    if name == "create_file":
        raw_path = str(args["path"])
        content = str(args["content"])
        overwrite = bool(args.get("overwrite", False))
        target, _root, label = resolve_mount_target(raw_path, is_write=True)

        prev_content: str | None = None
        if target.exists():
            if not overwrite:
                raise ValueError(f"File '{raw_path}' already exists. Pass overwrite=true or use edit_file.")
            prev_content = target.read_text(encoding="utf-8")

        backup_id = save_backup(label, prev_content, "create_overwrite" if prev_content is not None else "create")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Created {label} ({len(content)} chars, backup #{backup_id})."

    if name == "edit_file":
        raw_path = str(args["path"])
        target, _root, label = resolve_mount_target(raw_path, is_write=True)
        content = target.read_text(encoding="utf-8")
        old_text = args["old_text"]
        if old_text not in content:
            raise ValueError("old_text not found in file")
        backup_id = save_backup(label, content, "edit")
        updated = content.replace(old_text, args["new_text"], 1)
        target.write_text(updated, encoding="utf-8")
        return f"Updated {label} successfully (backup #{backup_id})."

    raise ValueError(f"Unknown tool: {name}")


@app.post("/mcp")
@app.get("/mcp")
async def mcp_endpoint(request: Request) -> JSONResponse:
    auth = request.headers.get("authorization", "")
    token = auth.removeprefix("Bearer ").strip()
    if not is_valid_access_token(token):
        base = get_base_url(request)
        return JSONResponse(
            status_code=401,
            content={"error": "unauthorized"},
            headers={"WWW-Authenticate": f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource/mcp"'},
        )

    if request.method == "GET":
        return JSONResponse({"status": "mcp-ready"})

    payload = await request.json()
    req_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params", {})

    if method == "initialize":
        result = {
            "protocolVersion": "2025-03-26",
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "hostelcode-mcp", "version": "0.3.0"},
        }
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})

    if method == "notifications/initialized":
        return JSONResponse({"jsonrpc": "2.0", "result": {}})

    if method == "tools/list":
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})

    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments", {})
        target_label = str(tool_args.get("path") or tool_args.get("query") or ".")
        try:
            text_out = run_tool(tool_name, tool_args)
            log_activity(tool_name, target_label, "ok")
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": text_out}]}})
        except Exception as exc:
            log_activity(tool_name, target_label, "error")
            return JSONResponse(
                {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}}
            )

    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


if __name__ == "__main__":
    print("=" * 60)
    print(f" HostelCode Workspace : {get_workspace_dir()}")
    print(f" SQLite DB            : {DB_PATH}")
    print(f" Dashboard UI         : http://127.0.0.1:{PORT}/ui")
    print(f" Local MCP URL        : http://127.0.0.1:{PORT}/mcp")
    print(f" Persistent LOGIN PIN : {get_login_pin()}")
    print("=" * 60)
    uvicorn.run(app, host="127.0.0.1", port=PORT)
