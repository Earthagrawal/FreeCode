"""Bind the selected local workspace to its durable T3 session over private stdio."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path
import shutil
import subprocess

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from unigravity.config import APP_DIR, BUNDLE_DIR, MEMORY_DIR
from unigravity.errors import UnigravityError
from unigravity.mounts import linked, mcp_path
from unigravity.server.db import db_connect, db_set, log_activity, select_workspace, selected_workspace, sha256_hex
from unigravity.server.security import require_localhost


def _project_id(root: Path) -> str:
    # The default thread already owns a durable ID, including in older projects.
    database = root / ".unigravity" / "memory.sqlite"
    if database.exists():
        storage(root)
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("""SELECT command_id FROM orchestration_events
                WHERE event_type = 'thread.created' AND command_id LIKE 'unigravity:default:%'
                ORDER BY sequence LIMIT 1""").fetchone()
        if row:
            project = row[0].removeprefix("unigravity:default:")
            if not re.fullmatch("[0-9a-f]{64}", project):
                raise ValueError("Invalid project identity")
            return project
    # Only used to locate a pre-project-storage M1 import.
    info = root.stat()
    # Windows creation time, never POSIX ctime (which changes on normal edits).
    birth = getattr(info, "st_birthtime_ns", info.st_ctime_ns if os.name == "nt" else 0)
    identity = [os.path.normcase(str(root)), info.st_dev, info.st_ino, birth]
    return hashlib.sha256(json.dumps(identity).encode("ascii")).hexdigest()


def revision(data: bytes | None) -> str:
    return hashlib.sha256(data).hexdigest() if data is not None else "absent"


def disk_revision(path: Path) -> str:
    try:
        return revision(path.read_bytes())
    except FileNotFoundError:
        return "absent"


def private_path(path: Path, *, folder: bool = False) -> Path:
    if linked(path) or path.resolve() != path:
        raise ValueError("Linked memory path")
    if path.exists():
        info = path.stat()
        if not (stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
            raise ValueError("Invalid memory path")
    return path


def storage(root: Path, *, create: bool = False) -> Path:
    directory = private_path(root / ".unigravity", folder=True)
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
        # Git reads this even when a user initializes the repository later.
        ignore = private_path(directory / ".gitignore")
        if not ignore.exists():
            with ignore.open("x", encoding="ascii") as output:
                output.write("*\n")
        elif ignore.read_text(encoding="utf-8").strip() != "*":
            raise ValueError("Unexpected memory ignore rules")
    for suffix in ("", "-wal", "-shm", "-journal"):
        private_path(directory / ("memory.sqlite" + suffix))
    artifacts = private_path(directory / "artifacts", folder=True)
    if create:
        artifacts.mkdir(mode=0o700, exist_ok=True)
    elif not (directory / "memory.sqlite").is_file():
        raise ValueError("Missing memory")
    return directory


def _bridge(root: Path, project: str, action: str, **args) -> dict:
    entry = BUNDLE_DIR / "memory" / "dist" / "session.mjs"
    bundled = APP_DIR / "runtimes" / "node" / "node.exe"
    node = str(bundled) if bundled.is_file() else shutil.which("node")
    if not entry.is_file() or not node:
        raise FileNotFoundError("Build memory and install Node.js 24 or later.")
    if root.resolve() != root or (action != "open" and _project_id(root) != project):
        raise ValueError("Workspace changed")
    directory = storage(root, create=action == "open")
    payload = {**args, "action": action, "project": project, "title": root.name.strip() or "Workspace",
               "database": str(directory / "memory.sqlite")}
    result = subprocess.run(
        [node, str(entry)], input=json.dumps(payload), cwd=entry.parent,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", timeout=15, check=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    session = json.loads(result.stdout)
    if not isinstance(session, dict) or session.get("projectId") != project or not session.get("sessionId"):
        raise ValueError("Invalid T3 session response")
    if args.get("session", session["sessionId"]) != session["sessionId"]:
        raise ValueError("Session changed")
    return session


def request_memory(root: Path, session: dict, action: str, **args) -> dict:
    return _bridge(root, session["projectId"], action, session=session["sessionId"], **args)


def sync_chat_index(root: Path, redact) -> None:
    """Refresh changed browser snapshots before searching. Positive FTS rowids belong to T3 events."""
    directory = storage(root)
    db = sqlite3.connect(directory / "memory.sqlite")
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY, chat TEXT, stamp TEXT, turn INTEGER, role TEXT,
                UNIQUE(chat, turn, role))""")
            indexed = dict(db.execute("SELECT chat, stamp FROM chat_messages GROUP BY chat"))
            for path in directory.glob("*.json"):
                if not re.fullmatch(r"(gemini|chatgpt|claude)-[a-zA-Z0-9_-]{1,100}", path.stem):
                    continue
                try:
                    info = private_path(path).stat()
                    stamp = f"{info.st_mtime_ns}:{info.st_size}:{info.st_ino}"
                    if indexed.get(path.stem) == stamp:
                        del indexed[path.stem]
                        continue
                    turns = json.loads(path.read_bytes())
                except (OSError, ValueError, RecursionError):
                    continue
                if not isinstance(turns, list) or not all(
                    isinstance(t, dict) and t.keys() == {"user", "assistant"}
                    and all(isinstance(v, str) for v in t.values()) for t in turns
                ):
                    continue
                indexed.pop(path.stem, None)
                _remove_chat(db, path.stem)
                for turn, pair in enumerate(turns, 1):
                    for role in ("user", "assistant"):
                        if not pair[role]:
                            continue
                        row = db.execute("INSERT INTO chat_messages(chat, stamp, turn, role) VALUES (?,?,?,?)",
                                         (path.stem, stamp, turn, role))
                        db.execute("INSERT INTO memory_search(rowid, body) VALUES (?,?)",
                                   (-row.lastrowid, redact(root, pair[role])))
            for chat in indexed:
                _remove_chat(db, chat)
    finally:
        db.close()


def _remove_chat(db, chat):
    db.execute("DELETE FROM memory_search WHERE rowid IN (SELECT -id FROM chat_messages WHERE chat=?)", (chat,))
    db.execute("DELETE FROM chat_messages WHERE chat=?", (chat,))


def write_private_file(path: Path, data: bytes) -> None:
    """Publish a complete replacement in the same private directory."""
    output = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, prefix="memory-", suffix=".part")
    temporary = Path(output.name)
    try:
        with output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def store_output(root: Path, text: str) -> list[str]:
    """Content-addressed UTF-8 pieces. Publish complete files before referencing them."""
    directory = storage(root) / "artifacts"
    chunks = []
    for start in range(0, len(text), 16384):
        data = text[start:start + 16384].encode()
        digest = revision(data)
        path = private_path(directory / (digest + ".chunk"))
        if not path.exists():
            write_private_file(path, data)
        elif disk_revision(path) != digest:
            raise ValueError("Damaged evidence")
        chunks.append(digest)
    return chunks


def read_chunk(root: Path, digest: str) -> str:
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid artifact")
    data = private_path(storage(root) / "artifacts" / (digest + ".chunk")).read_bytes()
    if revision(data) != digest:
        raise ValueError("Damaged evidence")
    return data.decode()


def clean_orphans(root: Path, retained: list[str]) -> int:
    # Every committed outcome counts as evidence, even after task completion.
    keep = set(retained)
    removed = 0
    for path in (storage(root) / "artifacts").iterdir():
        if re.fullmatch(r"memory-[a-z0-9_]{8}\.part", path.name):
            private_path(path).unlink()
            removed += 1
            continue
        if re.fullmatch(r"[0-9a-f]{64}\.chunk", path.name) and path.stem not in keep:
            if disk_revision(private_path(path)) == path.stem:
                path.unlink()
                removed += 1
    return removed


def _open(root: Path) -> dict:
    project = _project_id(root)
    # Keep a reset fence outside the project, never a second copy of its contents.
    key = "memory_m1_checked:" + project
    with db_connect() as conn:
        checked = conn.execute("SELECT 1 FROM config WHERE key = ?", (key,)).fetchone()
    legacy = MEMORY_DIR / "memory.sqlite"
    import_path = str(legacy) if not checked and legacy.is_file() else None
    if not import_path and not (root / ".unigravity" / "memory.sqlite").exists():
        project = secrets.token_hex(32)
    session = _bridge(root, project, "open", legacy=import_path)
    if not checked:
        db_set(key, "1")
    session.pop("context", None)
    pending = session.pop("pending")
    for intent in pending:
        if intent["status"] != "pending":
            continue
        try:
            current = disk_revision(mcp_path(root, intent["path"]))
        except (UnigravityError, ValueError, OSError):
            current = "unknown"
        matched = current == intent["after"]
        request_memory(root, session, "recover", record={
            "kind": "operation", "source": "observed", "tool": intent["tool"], "path": intent["path"],
            "operation": intent["operation"], "revision": current, "status": "ok" if matched else "uncertain",
            "text": "Expected bytes observed after interruption. Execution unverified." if matched
                    else "Interrupted write. Inspect disk and reconcile before retrying.",
        })
    return {"available": True, **session}


async def open_workspace_session(app: FastAPI, selected: Path | None = None, *, close: str | None = None) -> None:
    async with app.state.memory_lock:
        if close is not None and close != sha256_hex(app.state.selection):
            raise HTTPException(409, "Workspace changed.")
        if selected is not None or close is not None:
            select_workspace(selected)
            log_activity("workspace_switch", str(selected or ""), "ok")
        app.state.selection = secrets.token_hex(16)
        app.state.buffers = {}
        root = selected_workspace()
        app.state.memory_root = root
        panel = getattr(app.state, "web_panel", None)
        if panel is not None:
            await asyncio.to_thread(panel.switch_workspace, root, sha256_hex(app.state.selection))
        if root is None:
            app.state.memory_session = {"available": False, "reason": "Open a folder in V3."}
            return
        app.state.memory_session = {"available": False, "reason": "Opening session"}
        try:
            app.state.memory_session = await asyncio.to_thread(_open, root)
        except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError, KeyError) as exc:
            app.state.memory_session = {"available": False, "reason": type(exc).__name__}
            print(f"[Unigravity] Memory unavailable ({type(exc).__name__}). Editor still available.", flush=True)


async def session_status(request: Request) -> JSONResponse:
    """Local diagnostic only. Reading it never opens a session or records a visit."""
    require_localhost(request)
    if request.url.hostname not in {"127.0.0.1", "localhost", "::1"} or any(
        key in request.headers for key in ("forwarded", "x-forwarded-for", "x-forwarded-proto")
    ):
        raise HTTPException(403, "Localhost access only.")
    session = request.app.state.memory_session
    if session.get("available"):
        try:
            root = selected_workspace()
            if not root or session["projectId"] != _project_id(root):
                raise HTTPException(409, "Workspace changed. Reopen the folder.")
            storage(root)
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "Workspace unavailable.") from exc
    return JSONResponse(session, headers={"Cache-Control": "no-store"})
