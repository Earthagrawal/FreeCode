"""Single source of truth for Unigravity paths, env overrides, and runtime constants."""

from __future__ import annotations

import os
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", str(APP_DIR))).resolve()
else:
    APP_DIR = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = APP_DIR

UI_DIR = BUNDLE_DIR / "ui"
UI_FILE = UI_DIR / "index.html"
UI_STYLES_FILE = UI_DIR / "styles.css"
UI_SCRIPT_FILE = UI_DIR / "app.js"

ICON_DIR = BUNDLE_DIR / "icons"
ICON_PNG_FILE = ICON_DIR / "unigravity.png"
ICON_ICO_FILE = ICON_DIR / "unigravity.ico"

DB_PATH = Path(os.environ.get("UNIGRAVITY_DB_PATH", str(APP_DIR / "unigravity.db"))).resolve()
MEMORY_DIR = (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Unigravity" / "memory").resolve()
TUNNEL_EXE = APP_DIR / "unigravity-tunnel.exe"
WEB_PANEL_PROFILE_DIR = APP_DIR / "web_panel_profile"
DEFAULT_WORKSPACE = Path(os.environ.get("MCP_WORKSPACE_DIR", str(APP_DIR))).resolve()
PORT = int(os.environ.get("MCP_PORT", "8766"))
LOCAL_BASE = f"http://127.0.0.1:{PORT}"
UI_URL = f"{LOCAL_BASE}/ui"

MAX_PREVIEW_BYTES = 1024 * 1024  # 1 MB cap for center code editor/viewer
