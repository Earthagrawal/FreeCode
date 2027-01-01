"""Local Code OSS browser assets and a byte-preserving primary workspace provider."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time
from pathlib import Path, PureWindowsPath

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.routing import Host, Route, Router

from unigravity.config import MAX_PREVIEW_BYTES, PORT, UI_DIR
from unigravity.errors import UnigravityError
from unigravity.mounts import is_secret_or_blocked, linked as _linked, safe_resolve
from unigravity.server.db import get_workspace_dir, log_activity, save_backup, selected_workspace, sha256_hex
from unigravity.server.memory import open_workspace_session
from unigravity.server.security import require_localhost
from unigravity.shell.execution import get_connection

router = APIRouter()
_WRITE_LOCK = threading.Lock()
_MAX_BYTES = 128 * 1024 * 1024
_ASSETS = UI_DIR / "workbench"
_MIME = {
    ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
    ".html": "text/html", ".json": "application/json", ".wasm": "application/wasm",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf",
    ".svg": "image/svg+xml",
}


def _local(request: Request, *, api: bool = True) -> None:
    require_localhost(request)
    host = request.headers.get("host", "").lower()
    origin = request.headers.get("origin")
    if host not in {f"127.0.0.1:{PORT}", f"localhost:{PORT}", f"[::1]:{PORT}"}:
        raise HTTPException(403, "Local workbench only.")
    if origin is not None and origin != f"http://{host}":
        raise HTTPException(403, "Cross-origin request denied.")
    if api and request.headers.get("x-unigravity") != "workbench":
        raise HTTPException(403, "Workbench request required.")


def _invalid_part(part: str) -> bool:
    if part in ("", ".", "..") or any(c in part for c in ("\\", ":", "\0")):
        return True
    if os.name != "nt":
        return False
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(part)
    return part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()


def _resolve(root: Path, path: str) -> Path:
    # Keep the lexical name for case-only renames. Never follow a junction or
    # symlink, even one that currently points at a different file in this mount.
    if path in ("", "."):
        return root
    target = root
    for part in path.split("/"):
        if _invalid_part(part):
            raise HTTPException(403, "Invalid workspace path.")
        target /= part
        if _linked(target):
            raise HTTPException(403, "Linked paths are not available in this workspace.")
    try:
        resolved = safe_resolve(path, root, allow_dir=True, allow_local_ui_files=True)
    except UnigravityError as exc:
        raise HTTPException(exc.http_status, str(exc)) from exc
    if target != resolved:
        raise HTTPException(403, "Aliased paths are not available in this workspace.")
    return target


def _asset(asset: str, frame_policy: dict[str, str]):
    if _linked(_ASSETS):
        raise HTTPException(403, "The workbench asset directory must be local.")
    path = _resolve(_ASSETS.resolve(), asset)
    if not path.is_file():
        if asset == "index.html":
            return HTMLResponse(
                '<body style="background:#181818;color:#ddd;font:15px system-ui;padding:2em">'
                '<h2>Build the editor first</h2>Run <code>node web/build.mjs</code> '
                'in Unigravity_v3, then reload this window.</body>', status_code=503,
            )
        raise HTTPException(404, "Workbench asset missing.")
    return FileResponse(path, media_type=_MIME.get(path.suffix.lower()), headers={
        "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
        **frame_policy,
    })


@router.get("/ui/workbench/{asset:path}")
def workbench_asset(request: Request, asset: str):
    _local(request, api=False)
    return _asset(asset or "index.html", {"X-Frame-Options": "SAMEORIGIN"})


_WEBVIEW_FILES = {
    "out/vs/workbench/contrib/webview/browser/pre/index.html",
    "out/vs/workbench/contrib/webview/browser/pre/service-worker.js",
    "out/vs/workbench/contrib/webview/browser/pre/fake.html",
    "extensions/ipynb/notebook-out/cellAttachmentRenderer.js",
    "extensions/notebook-renderers/renderer-out/index.js",
    "extensions/markdown-language-features/notebook-out/index.js",
}


def _webview_asset(request: Request):
    require_localhost(request)
    asset = request.path_params["asset"]
    if (not re.fullmatch(rf"[0-9a-v]{{52}}\.localhost:{PORT}", request.headers.get("host", ""))
            or asset not in _WEBVIEW_FILES):
        raise HTTPException(404, "Unknown webview resource.")
    return _asset(asset, {
        "Content-Security-Policy": (
            f"frame-ancestors 'self' http://127.0.0.1:{PORT} http://localhost:{PORT} http://[::1]:{PORT}"
        )
    })


# The Code OSS origin hash is checked in the upstream pre/index.html. Reserve the
# entire host so other paths (including the dashboard and APIs) never fall through.
webview_host = Host("{origin}.localhost", app=Router(routes=[
    Route("/ui/workbench/{asset:path}", _webview_asset),
]))


def _mount_id(root: Path) -> str:
    return sha256_hex(os.path.normcase(str(root)))


def _terminal_local(request: Request) -> None:
    _local(request)
    if (request.headers.get("origin") != f"http://{request.headers['host']}"
            or request.headers.get("sec-fetch-site") != "same-origin"
            or any(h in request.headers for h in ("forwarded", "x-forwarded-for", "x-forwarded-proto"))):
        raise HTTPException(403, "Local workbench only.")


@router.post("/api/workbench/terminal-connection")
def terminal_connection(request: Request, response: Response):
    """Only the local workbench can request the running Code OSS session."""
    _terminal_local(request)
    response.headers["Cache-Control"] = "no-store"
    return get_connection()


@router.get("/api/workbench/mount")
async def workbench_mount(request: Request, response: Response):
    _local(request)
    response.headers["Cache-Control"] = "no-store"
    root = get_workspace_dir().resolve()
    selected = selected_workspace() == root
    client = secrets.token_hex(12)
    if selected:
        # A workbench can restore unsaved copies during startup.
        request.app.state.buffers[client] = (0, time.monotonic(), {"*"})
    return {"id": _mount_id(root), "name": root.name, "path": str(root), "caseSensitive": os.name != "nt",
            "selected": selected, "generation": sha256_hex(request.app.state.selection), "client": client}


@router.post("/api/workbench/close")
async def close_workspace(request: Request, generation: str):
    _local(request)
    await open_workspace_session(request.app, close=generation)
    return {}


@router.post("/api/workbench/buffers")
async def buffer_status(request: Request, generation: str, client: str, version: int):
    _local(request)
    body = await request.json()
    state = request.app.state
    if generation != sha256_hex(state.selection) or client not in state.buffers:
        raise HTTPException(409, "Workspace changed.")
    if body is not None and (not isinstance(body, list) or not all(isinstance(p, str) for p in body)):
        raise HTTPException(400, "Expected dirty paths.")
    if version > state.buffers.get(client, (-1,))[0]:
        # A delayed heartbeat cannot resurrect an editor closed by pagehide.
        state.buffers[client] = (version, time.monotonic(), None if body is None else {os.path.normcase(p) for p in body})
    return {}


def _stat(target: Path) -> dict[str, int]:
    info = target.stat()
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise HTTPException(403, "Only folders and regular files are supported.")
    return {
        "type": 2 if stat.S_ISDIR(info.st_mode) else 1,
        "size": info.st_size,
        "ctime": info.st_ctime_ns // 1_000_000,
        "mtime": info.st_mtime_ns // 1_000_000,
    }


def _poll(root: Path, body: bytes):
    paths = json.loads(body)
    if not isinstance(paths, list) or len(paths) > 4096 or not all(isinstance(p, str) for p in paths):
        raise HTTPException(400, "Expected a list of up to 4096 paths.")
    result = []
    for path in paths:
        try:
            result.append(_stat(_resolve(root, path)))
        except (FileNotFoundError, NotADirectoryError, PermissionError, HTTPException):
            result.append(None)
    return result


def _children(root: Path, folder: Path, *, modifying: bool = False):
    for child in folder.iterdir():
        if is_secret_or_blocked(child, root, allow_local_ui_files=True) or _linked(child):
            if modifying:
                raise HTTPException(403, "Folder contains protected or linked entries.")
            continue
        yield child


def _check_tree(root: Path, target: Path) -> None:
    """Preflight the whole directory before deleting or moving any part of it."""
    for child in _children(root, target, modifying=True):
        if child.is_dir():
            _check_tree(root, child)


def _write(root: Path, target: Path, rel: str, body: bytes, create: bool, overwrite: bool) -> None:
    if not target.exists():
        if not create:
            raise HTTPException(404, "File does not exist.")
        with target.open("xb") as output:
            output.write(body)
        return
    if not overwrite:
        raise HTTPException(409, "File already exists.")
    if _stat(target)["size"] <= MAX_PREVIEW_BYTES:
        previous = target.read_bytes()
        if previous == body:
            return
        if b"\0" not in previous:
            try:
                text = previous.decode("utf-8")
            except UnicodeDecodeError:
                pass
            else:
                save_backup(rel, text, "workbench_edit", workspace=root)
    # A failed save must not leave the user's original file truncated.
    output = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(body)
        shutil.copymode(target, temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _workspace(mount: str) -> Path:
    root = get_workspace_dir().resolve()
    if mount != _mount_id(root):
        raise HTTPException(410, "Workspace changed. Reopen the current folder.")
    return root


def _dispatch(operation: str, mount: str, path: str, to: str, create: bool,
              overwrite: bool, recursive: bool, body: bytes):
    root = _workspace(mount)
    if operation == "poll":
        return _poll(root, body)
    target = _resolve(root, path)
    if operation == "stat":
        return _stat(target)
    if operation == "readdir":
        return [[child.name, 2 if child.is_dir() else 1] for child in _children(root, target)]
    if operation == "read":
        if _stat(target)["size"] > _MAX_BYTES:
            raise HTTPException(413, "File exceeds the 128 MiB editor limit.")
        return Response(target.read_bytes(), media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    if target == root:
        raise HTTPException(403, "Cannot modify the workspace root.")
    with _WRITE_LOCK:
        target = _resolve(_workspace(mount), path)
        if operation == "write":
            _write(root, target, path, body, create, overwrite)
        elif operation == "mkdir":
            target.mkdir()
        elif operation == "rename":
            destination = _resolve(root, to)
            if destination == root:
                raise HTTPException(403, "Cannot replace the workspace root.")
            if destination != target and destination.exists() and not overwrite:
                raise HTTPException(409, "Destination already exists.")
            if target.is_dir():
                _check_tree(root, target)
            if overwrite:
                target.replace(destination)
            else:
                target.rename(destination)
        elif operation == "delete":
            if target.is_dir() and recursive:
                _check_tree(root, target)
                shutil.rmtree(target)
            elif target.is_dir():
                target.rmdir()
            else:
                target.unlink()
        else:
            raise HTTPException(400, "Unsupported operation.")
        log_activity("ui_" + operation, path, "ok")
        return {}


@router.post("/api/workbench/fs/{operation}")
async def workbench_files(request: Request, operation: str, mount: str, path: str = ".",
                          to: str = "", create: bool = False, overwrite: bool = False,
                          recursive: bool = False):
    _local(request)
    try:
        body = b""
        if operation in {"write", "poll"}:
            if int(request.headers.get("content-length", "0")) > _MAX_BYTES:
                raise HTTPException(413, "File exceeds the 128 MiB editor limit.")
            chunks = []
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > _MAX_BYTES:
                    raise HTTPException(413, "File exceeds the 128 MiB editor limit.")
                chunks.append(chunk)
            body = b"".join(chunks)
            chunks.clear()
        return await asyncio.to_thread(
            _dispatch, operation, mount, path, to, create, overwrite, recursive, body,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(409, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except NotADirectoryError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
