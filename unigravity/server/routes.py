"""Localhost-only dashboard UI, workspace/file APIs, backups, extra folders, and web-panel routes."""

from __future__ import annotations

import asyncio
import secrets
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from unigravity.config import (
    ICON_ICO_FILE,
    ICON_PNG_FILE,
    MAX_PREVIEW_BYTES,
    PORT,
    UI_FILE,
    UI_SCRIPT_FILE,
    UI_STYLES_FILE,
)
from unigravity.errors import UnigravityError
from unigravity.mounts import (
    DIMMED_DIRS,
    is_secret_or_blocked,
    resolve_mount_target as _resolve_mount_target,
    safe_resolve as _safe_resolve,
    validate_workspace_dir,
)
from unigravity.server.db import (
    db_connect,
    db_get,
    db_set,
    get_extra_folders,
    get_login_pin,
    get_workspace_dir,
    log_activity,
    save_backup,
)
from unigravity.server.memory import open_workspace_session
from unigravity.server.security import require_localhost

LANG_BY_EXT = {
    ".py": "python", ".go": "go", ".js": "javascript", ".mjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".jsx": "javascript",
    ".html": "html", ".htm": "html", ".css": "css", ".json": "json",
    ".md": "markdown", ".ps1": "powershell", ".bat": "batch", ".sh": "shell",
    ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".sql": "sql",
    ".txt": "text", ".spec": "python", ".mod": "go", ".sum": "text",
}


def resolve_mount_target(
    raw_path: str,
    *,
    allow_dir: bool = False,
    is_write: bool = False,
    allow_local_ui_files: bool = False,
) -> tuple[Path, Path, str]:
    """Resolve primary workspace or extra folder path via the unified unigravity.mounts boundary."""
    return _resolve_mount_target(
        raw_path,
        get_workspace_dir(),
        get_extra_folders(),
        allow_dir=allow_dir,
        is_write=is_write,
        allow_local_ui_files=allow_local_ui_files,
    )


def _resolve_ui_target(rel_path: str, *, allow_dir: bool = False) -> Path:
    try:
        return _safe_resolve(rel_path, get_workspace_dir(), allow_dir=allow_dir, allow_local_ui_files=True)
    except UnigravityError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc


def _open_native_folder_dialog(initial_dir: str) -> str:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    selected = filedialog.askdirectory(initialdir=initial_dir, title="Select Unigravity Project Folder")
    root.destroy()
    return selected or ""


def _web_panel_call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def build_control_router(
    web_panel_manager: Any,
    terminate_fn: Callable[[], None],
) -> APIRouter:
    router = APIRouter()

    @router.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "app": "Unigravity", "workspace": str(get_workspace_dir())}

    @router.get("/api/icon")
    async def api_icon():
        if not ICON_PNG_FILE.exists():
            raise HTTPException(status_code=404, detail="Icon not found.")
        return FileResponse(ICON_PNG_FILE, media_type="image/png")

    @router.get("/favicon.ico")
    async def favicon():
        target = ICON_ICO_FILE if ICON_ICO_FILE.exists() else ICON_PNG_FILE
        if not target.exists():
            raise HTTPException(status_code=404, detail="Icon not found.")
        media = "image/x-icon" if target.suffix == ".ico" else "image/png"
        return FileResponse(target, media_type=media)

    @router.get("/ui", response_class=HTMLResponse)
    async def dashboard_ui(request: Request) -> HTMLResponse:
        require_localhost(request)
        if not UI_FILE.exists():
            return HTMLResponse("<h3>Unigravity UI file (ui/index.html) not found.</h3>", status_code=404)
        return HTMLResponse(UI_FILE.read_text(encoding="utf-8"))

    @router.get("/ui/styles.css")
    async def dashboard_styles(request: Request):
        require_localhost(request)
        if not UI_STYLES_FILE.exists():
            raise HTTPException(status_code=404, detail="styles.css not found.")
        return FileResponse(UI_STYLES_FILE, media_type="text/css")

    @router.get("/ui/app.js")
    async def dashboard_script(request: Request):
        require_localhost(request)
        if not UI_SCRIPT_FILE.exists():
            raise HTTPException(status_code=404, detail="app.js not found.")
        return FileResponse(UI_SCRIPT_FILE, media_type="application/javascript")

    @router.get("/api/status")
    async def api_status(request: Request) -> dict[str, Any]:
        require_localhost(request)
        tips = request.app.state.memory_tips
        tunnel = getattr(request.app.state, "tunnel", None)
        return {
            "setup_state": tunnel.setup_state() if tunnel else None,
            "had_tunnel": bool(tunnel and tunnel.had_tunnel),
            "app": "Unigravity",
            "memory_tip": tips[0] if tips else None,
            "workspace": str(get_workspace_dir()),
            "login_pin": get_login_pin(),
            "port": PORT,
            "public_url": db_get("public_url", ""),
            "tunnel_live": db_get("tunnel_live", "0") == "1",
        }

    @router.post("/api/memory/tips/{milestone}/seen")
    async def memory_tip_seen(request: Request, milestone: int):
        require_localhost(request)
        tips = request.app.state.memory_tips
        if tips and tips[0] == milestone:
            tips.pop(0)
        return {"status": "ok"}

    @router.post("/api/workspace")
    async def api_set_workspace(request: Request) -> dict[str, Any]:
        require_localhost(request)
        body = await request.json()
        raw_path = str(body.get("path", "")).strip()
        try:
            valid = validate_workspace_dir(raw_path)
        except (UnigravityError, ValueError) as exc:
            raise HTTPException(status_code=getattr(exc, "http_status", 400), detail=str(exc)) from exc
        await open_workspace_session(request.app, valid)
        return {"status": "ok", "workspace": str(valid)}

    @router.post("/api/pick-folder")
    async def api_pick_folder(request: Request) -> dict[str, Any]:
        require_localhost(request)
        current = str(get_workspace_dir())
        selected = await asyncio.to_thread(_open_native_folder_dialog, current)
        if not selected:
            return {"status": "cancelled", "workspace": current}
        try:
            valid = validate_workspace_dir(selected)
        except (UnigravityError, ValueError) as exc:
            raise HTTPException(status_code=getattr(exc, "http_status", 400), detail=str(exc)) from exc
        await open_workspace_session(request.app, valid)
        return {"status": "ok", "workspace": str(valid)}

    @router.post("/api/pin/rotate")
    async def api_rotate_pin(request: Request) -> dict[str, Any]:
        require_localhost(request)
        new_pin = secrets.token_hex(3).upper()
        db_set("login_pin", new_pin)
        return {"status": "ok", "login_pin": new_pin}

    @router.post("/api/shutdown")
    async def api_shutdown(request: Request) -> dict[str, Any]:
        require_localhost(request)
        log_activity("system_shutdown", "all_processes", "requested")

        def _do_shutdown() -> None:
            time.sleep(0.4)
            terminate_fn()

        threading.Thread(target=_do_shutdown, daemon=True).start()
        return {"status": "ok", "message": "Unigravity is shutting down entirely."}

    @router.post("/api/tunnel/{action}")
    async def tunnel_action(request: Request, action: str):
        require_localhost(request)
        tunnel = getattr(request.app.state, "tunnel", None)
        if not tunnel:
            raise HTTPException(409, "Start Unigravity.exe to use the tunnel.")
        if action == "retry":
            await asyncio.to_thread(tunnel.retry_tunnel)
            return {"ok": True}
        url = {
            "signin": tunnel.sign_in_url,
            "dns": "https://console.tailscale.com/admin/dns",
            "funnel": "https://console.tailscale.com/admin/acls/file",
        }.get(action)
        if not url:
            raise HTTPException(409, "No pending setup link.")
        try:
            return {"ok": await asyncio.to_thread(webbrowser.open, url)}
        except (OSError, webbrowser.Error):
            return {"ok": False}

    @router.post("/api/health-check")
    async def api_health_check(request: Request) -> dict[str, Any]:
        require_localhost(request)
        public_url = db_get("public_url", "")
        if not public_url:
            return {"ok": False, "message": "No public .ts.net URL detected yet. Launch via Start Unigravity.bat (option 1)."}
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

    @router.get("/api/backups")
    async def list_backups(request: Request) -> list[dict[str, Any]]:
        require_localhost(request)
        with db_connect() as conn:
            rows = conn.execute(
                  "SELECT id, file_path, action, created_at, workspace IS NULL AS legacy "
                  "FROM backups WHERE workspace = ? OR workspace IS NULL ORDER BY id DESC LIMIT 30",
                  (str(get_workspace_dir().resolve()),),
            ).fetchall()
            return [dict(r) for r in rows]

    @router.post("/api/undo/{backup_id}")
    async def undo_backup(backup_id: int, request: Request) -> dict[str, Any]:
        require_localhost(request)
        with db_connect() as conn:
            row = conn.execute(
                "SELECT id, file_path, previous_content, action, workspace FROM backups WHERE id = ?",
                (backup_id,),
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Backup not found")

        workspace = get_workspace_dir().resolve()
        if row["workspace"] and Path(row["workspace"]) != workspace:
            raise HTTPException(status_code=409, detail="This backup belongs to a different workspace.")
        try:
            if row["action"] == "workbench_edit":
                target = _safe_resolve(str(row["file_path"]), workspace, allow_local_ui_files=True)
            else:
                target, _root, _label = _resolve_mount_target(
                    str(row["file_path"]), workspace, get_extra_folders(), is_write=True, allow_local_ui_files=True
                )
        except (UnigravityError, ValueError) as exc:
            raise HTTPException(status_code=getattr(exc, "http_status", 403), detail=str(exc)) from exc
        if row["previous_content"] is None:
            if target.exists():
                target.unlink()
            log_activity("undo", str(row["file_path"]), "reverted")
            return {"status": "reverted", "detail": f"Removed created file {row['file_path']}"}

        target.parent.mkdir(parents=True, exist_ok=True)
        if row["action"] in ("workbench_edit", "mcp_edit", "mcp_create_overwrite"):
            target.write_bytes(row["previous_content"].encode("utf-8"))
        else:
            target.write_text(str(row["previous_content"]), encoding="utf-8")
        log_activity("undo", str(row["file_path"]), "reverted")
        return {"status": "reverted", "detail": f"Restored {row['file_path']} from backup #{backup_id}"}

    @router.get("/api/activity")
    async def list_activity(request: Request) -> list[dict[str, Any]]:
        require_localhost(request)
        with db_connect() as conn:
            rows = conn.execute(
                "SELECT id, tool_name, target, status, created_at FROM activity_log ORDER BY id DESC LIMIT 40"
            ).fetchall()
            return [dict(r) for r in rows]

    @router.get("/api/tree")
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
            if p.name.lower() == ".unigravity":
                continue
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

    @router.get("/api/file")
    async def api_read_file(request: Request, path: str) -> dict[str, Any]:
        require_localhost(request)
        try:
            target, _root, rel = resolve_mount_target(path, is_write=False, allow_local_ui_files=True)
        except UnigravityError as exc:
            raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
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

    @router.post("/api/file/create")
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

    @router.post("/api/file/save")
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
            target, _root, rel = resolve_mount_target(raw_path, is_write=True, allow_local_ui_files=True)
        except UnigravityError as exc:
            raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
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

    @router.post("/api/folder/create")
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

    @router.get("/api/extra-folders")
    async def api_list_extra_folders(request: Request) -> dict[str, Any]:
        require_localhost(request)
        return {"folders": get_extra_folders()}

    @router.post("/api/extra-folders/add")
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
        except (UnigravityError, ValueError) as exc:
            raise HTTPException(status_code=getattr(exc, "http_status", 400), detail=str(exc)) from exc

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

    @router.post("/api/extra-folders/toggle-edit")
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

    @router.post("/api/extra-folders/remove")
    async def api_remove_extra_folder(request: Request) -> dict[str, Any]:
        require_localhost(request)
        body = await request.json()
        folder_path = str(body.get("path", "")).strip()
        with db_connect() as conn:
            conn.execute("DELETE FROM extra_folders WHERE path = ?", (folder_path,))
        log_activity("extra_folder_remove", folder_path, "ok")
        return {"status": "ok", "folders": get_extra_folders()}

    @router.get("/api/web-panel/state")
    async def api_web_panel_state(request: Request) -> dict[str, Any]:
        require_localhost(request)
        return await asyncio.to_thread(web_panel_manager.get_state)

    async def change_panel(body: dict, action: Callable, *args: Any, **kwargs: Any) -> dict:
        state = await asyncio.to_thread(_web_panel_call, web_panel_manager.apply,
                                        body.get("generation"), action, *args, **kwargs)
        if state is None:
            raise HTTPException(409, "Workspace changed.")
        return {"status": "ok", "state": state}

    @router.post("/api/web-panel/settings")
    async def api_web_panel_settings(request: Request) -> dict[str, Any]:
        require_localhost(request)
        body = await request.json()
        result = await change_panel(body, web_panel_manager.update_settings, body)
        return {**result, "settings": result["state"]["settings"]}

    @router.post("/api/web-panel/toolbar")
    async def api_web_panel_toolbar(request: Request) -> dict[str, Any]:
        require_localhost(request)
        body = await request.json()
        return await change_panel(body, web_panel_manager.toolbar, body.get("command"))

    @router.post("/api/web-panel/tabs/open")
    async def api_web_panel_open_tab(request: Request) -> dict[str, Any]:
        require_localhost(request)
        body = await request.json()
        raw_url = str(body.get("url", "")).strip() or web_panel_manager.get_settings()["default_url"]
        return await change_panel(body, web_panel_manager.open_tab, raw_url, launch=bool(body.get("launch", True)))

    @router.post("/api/web-panel/tabs/activate")
    async def api_web_panel_activate_tab(request: Request) -> dict[str, Any]:
        require_localhost(request)
        body = await request.json()
        return await change_panel(body, web_panel_manager.activate_tab, body.get("id"))

    @router.post("/api/web-panel/tabs/close")
    async def api_web_panel_close_tab(request: Request) -> dict[str, Any]:
        require_localhost(request)
        body = await request.json()
        return await change_panel(body, web_panel_manager.close_tab, body.get("id"))

    @router.post("/api/web-panel/tabs/move")
    async def api_web_panel_move_tab(request: Request) -> dict[str, Any]:
        require_localhost(request)
        body = await request.json()
        return await change_panel(body, web_panel_manager.move_tab, body.get("id"), body.get("target"))

    @router.post("/api/web-panel/navigate")
    async def api_web_panel_navigate(request: Request) -> dict[str, Any]:
        require_localhost(request)
        body = await request.json()
        return await change_panel(body, web_panel_manager.navigate_active, str(body.get("url", "")))

    @router.post("/api/web-panel/launch")
    async def api_web_panel_launch(request: Request) -> dict[str, Any]:
        require_localhost(request)
        return await change_panel(await request.json(), web_panel_manager.launch_active)

    @router.post("/api/web-panel/bounds")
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

    @router.post("/api/web-panel/visibility")
    async def api_web_panel_visibility(request: Request) -> dict[str, Any]:
        require_localhost(request)
        body = await request.json()
        await asyncio.to_thread(web_panel_manager.set_visibility, bool(body.get("visible", True)))
        return {"status": "ok", "visible": web_panel_manager.visible}

    @router.post("/api/web-panel/close-browser")
    async def api_web_panel_close_browser(request: Request) -> dict[str, Any]:
        require_localhost(request)
        return await change_panel(await request.json(), web_panel_manager.close_all)

    return router
