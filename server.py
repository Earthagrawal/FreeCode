"""Composition root and standalone entrypoint for Unigravity FastAPI + MCP server."""

import os
import subprocess
import sys
from typing import Callable

import uvicorn

from unigravity.config import DB_PATH, PORT, WEB_PANEL_PROFILE_DIR
from unigravity.server.app import (
    TOOL_CONTEXT,
    TOOL_REGISTRY,
    TOOLS,
    create_app,
    run_tool,
)
from unigravity.server.db import db_get, db_set, get_login_pin, get_workspace_dir, init_db
from unigravity.shell.web_panel import WebPanelManager

SHUTDOWN_CALLBACK: Callable[[], None] | None = None


def register_shutdown_callback(cb: Callable[[], None]) -> None:
    global SHUTDOWN_CALLBACK
    SHUTDOWN_CALLBACK = cb


init_db()
web_panel_manager = WebPanelManager(WEB_PANEL_PROFILE_DIR, db_get, db_set)


def terminate_system_processes() -> None:
    """Terminate the tunnel process, web companion, and self."""
    if SHUTDOWN_CALLBACK:
        # The desktop launcher can veto shutdown while files remain unsaved.
        SHUTDOWN_CALLBACK()
        return
    db_set("tunnel_live", "0")
    try:
        web_panel_manager.close_all()
    except Exception:
        pass
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/IM", "unigravity-tunnel.exe"],
                capture_output=True,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
        except Exception:
            pass
    try:
        os._exit(0)
    except Exception:
        sys.exit(0)


app = create_app(web_panel_manager, terminate_system_processes)

__all__ = [
    "TOOL_CONTEXT",
    "TOOL_REGISTRY",
    "TOOLS",
    "app",
    "create_app",
    "db_get",
    "db_set",
    "get_login_pin",
    "get_workspace_dir",
    "register_shutdown_callback",
    "run_tool",
    "terminate_system_processes",
    "web_panel_manager",
]

if __name__ == "__main__":
    print("=" * 60)
    print(f" Unigravity Workspace : {get_workspace_dir()}")
    print(f" SQLite DB            : {DB_PATH}")
    print(f" Dashboard UI         : http://127.0.0.1:{PORT}/ui")
    print(f" Local MCP URL        : http://127.0.0.1:{PORT}/mcp")
    print(f" Persistent LOGIN PIN : {get_login_pin()}")
    print("=" * 60)
    uvicorn.run(app, host="127.0.0.1", port=PORT)
