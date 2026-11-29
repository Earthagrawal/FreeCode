"""
HostelCode Unified Desktop Launcher (Dev + Standalone PyInstaller .exe)
- Runs FastAPI MCP server in-process on 127.0.0.1:8766 (no Python install needed in .exe)
- Launches & supervises unigravity-tunnel.exe (:443) from the same folder
- Captures the permanent .ts.net/mcp URL from tunnel stdout and saves it to SQLite
- Runs a one-time public /health check and shows a Windows tray notification
- Opens the HostelCode UI in frameless app mode (Edge/Chrome --app)
- Provides a System Tray icon (Open Dashboard, Copy URL, Copy PIN, Switch Folder, Quit)
"""

import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn
import server as mcp_server
import desktop_window

APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
DB_PATH = APP_DIR / "hostelcode.db"
TUNNEL_EXE = APP_DIR / "unigravity-tunnel.exe"
PORT = int(os.environ.get("MCP_PORT", "8766"))
LOCAL_BASE = f"http://127.0.0.1:{PORT}"
UI_URL = f"{LOCAL_BASE}/ui"

URL_PATTERN = re.compile(r"https://[a-zA-Z0-9.-]+\.ts\.net/mcp")
LOGIN_URL_PATTERN = re.compile(r"https://login\.tailscale\.com/\S+")


def db_set(key: str, value: str) -> None:
    try:
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, value))
    except Exception:
        pass


def db_get(key: str, default: str = "") -> str:
    try:
        with sqlite3.connect(DB_PATH) as conn:
            row = conn.execute("SELECT value FROM config WHERE key = ?", (key,)).fetchone()
            return str(row[0]) if row else default
    except Exception:
        return default


def is_local_server_up() -> bool:
    try:
        with urllib.request.urlopen(f"{LOCAL_BASE}/health", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def is_tunnel_running() -> bool:
    if os.name != "nt":
        return False
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"IMAGENAME eq {TUNNEL_EXE.name}"],
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return TUNNEL_EXE.name.lower() in out.lower()
    except Exception:
        return False


def open_dashboard() -> None:
    """Open the HostelCode UI in frameless app mode (Edge/Chrome) or default browser."""
    browser_candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for exe in browser_candidates:
        if exe and Path(exe).exists():
            try:
                subprocess.Popen(
                    [exe, f"--app={UI_URL}", "--start-maximized"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except OSError:
                continue
    webbrowser.open(UI_URL)


def copy_to_clipboard(text: str) -> None:
    if not text:
        return
    try:
        if os.name == "nt":
            subprocess.run(["clip"], input=text.encode("utf-8"), check=False, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            import tkinter as tk
            r = tk.Tk()
            r.withdraw()
            r.clipboard_clear()
            r.clipboard_append(text)
            r.update()
            r.destroy()
    except Exception:
        pass


class HostelCodeLauncher:
    def __init__(self) -> None:
        self.uvicorn_server: uvicorn.Server | None = None
        self.tunnel_proc: subprocess.Popen | None = None
        self.public_url: str = db_get("public_url", "")
        self.tray_icon = None
        self.stop_event = threading.Event()
        self.health_notified = False

    def notify(self, title: str, message: str) -> None:
        print(f"[HostelCode] {title}: {message}", flush=True)
        if self.tray_icon is not None:
            try:
                self.tray_icon.notify(message, title)
            except Exception:
                pass

    def start_server(self) -> None:
        mcp_server.register_shutdown_callback(self.shutdown)
        if is_local_server_up():
            print(f"[HostelCode] Reusing already-running server on {LOCAL_BASE}", flush=True)
            return

        config = uvicorn.Config(
            mcp_server.app,
            host="127.0.0.1",
            port=PORT,
            log_level="warning",
            access_log=False,
        )
        self.uvicorn_server = uvicorn.Server(config)
        # Prevent uvicorn from overriding signal handlers on worker thread
        self.uvicorn_server.install_signal_handlers = lambda: None
        threading.Thread(target=self.uvicorn_server.run, daemon=True).start()

        for _ in range(40):
            if is_local_server_up():
                break
            time.sleep(0.2)

    def start_tunnel(self) -> None:
        if not TUNNEL_EXE.exists():
            print(f"[HostelCode] Warning: {TUNNEL_EXE.name} not found. Running local-only.", flush=True)
            return
        if is_tunnel_running():
            print(f"[HostelCode] Reusing already-running {TUNNEL_EXE.name}", flush=True)
            if self.public_url:
                threading.Thread(target=self._one_time_health_check, daemon=True).start()
            return

        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.tunnel_proc = subprocess.Popen(
            [str(TUNNEL_EXE)],
            cwd=str(APP_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            creationflags=creationflags,
        )
        threading.Thread(target=self._watch_tunnel, args=(self.tunnel_proc,), daemon=True).start()

    def _watch_tunnel(self, proc: subprocess.Popen) -> None:
        if not proc.stdout:
            return
        login_opened = False
        for line in proc.stdout:
            if self.stop_event.is_set():
                break
            text = line.rstrip()
            print(f"[tunnel] {text}", flush=True)

            if not login_opened:
                lm = LOGIN_URL_PATTERN.search(text)
                if lm:
                    login_opened = True
                    self.notify("Tailscale Sign-In Needed", "Opening Tailscale login page in your browser...")
                    webbrowser.open(lm.group(0))

            um = URL_PATTERN.search(text)
            if um:
                self.public_url = um.group(0)
                db_set("public_url", self.public_url)
                db_set("tunnel_live", "0")
                threading.Thread(target=self._one_time_health_check, daemon=True).start()

    def _one_time_health_check(self) -> None:
        if not self.public_url or self.health_notified:
            return
        health_url = self.public_url.removesuffix("/mcp") + "/health"
        for _ in range(10):
            if self.stop_event.is_set():
                return
            try:
                with urllib.request.urlopen(health_url, timeout=8) as resp:
                    if resp.status == 200:
                        db_set("tunnel_live", "1")
                        self.health_notified = True
                        self.notify("HostelCode is Live", f"URL ready: {self.public_url}")
                        return
            except Exception:
                time.sleep(3)

    def trigger_folder_picker(self) -> None:
        try:
            req = urllib.request.Request(f"{LOCAL_BASE}/api/pick-folder", method="POST")
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("workspace"):
                    self.notify("Workspace Switched", data["workspace"])
        except Exception as exc:
            self.notify("Folder Switch", f"Could not switch folder: {exc}")

    def shutdown(self) -> None:
        self.stop_event.set()
        db_set("tunnel_live", "0")
        try:
            mcp_server.web_panel_manager.close_all()
        except Exception:
            pass
        if self.uvicorn_server is not None:
            self.uvicorn_server.should_exit = True
        if self.tunnel_proc and self.tunnel_proc.poll() is None:
            try:
                self.tunnel_proc.terminate()
                self.tunnel_proc.wait(timeout=4)
            except Exception:
                try:
                    self.tunnel_proc.kill()
                except Exception:
                    pass
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        if getattr(self, "native_bridge", None) is not None:
            try:
                self.native_bridge.close_window()
            except Exception:
                pass

    def open_or_focus_ui(self) -> None:
        if getattr(self, "native_bridge", None) is not None and self.native_bridge.is_running():
            self.native_bridge.focus_window()
        else:
            open_dashboard()

    def run_tray(self, *, blocking: bool = True) -> None:
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            if not blocking:
                return
            print("[HostelCode] pystray/Pillow not installed — running in console mode (Press Ctrl+C to quit).")
            print(f"[HostelCode] Dashboard: {UI_URL}")
            try:
                while not self.stop_event.is_set():
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
            finally:
                self.shutdown()
            return

        img = Image.new("RGBA", (64, 64), (18, 17, 19, 255))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(231, 138, 83, 255))
        draw.ellipse((40, 10, 54, 24), fill=(74, 222, 128, 255))
        draw.rectangle((16, 20, 24, 46), fill=(18, 17, 19, 255))
        draw.rectangle((34, 20, 42, 46), fill=(18, 17, 19, 255))
        draw.rectangle((24, 30, 34, 36), fill=(18, 17, 19, 255))

        menu = pystray.Menu(
            pystray.MenuItem("Open HostelCode IDE", lambda icon, item: self.open_or_focus_ui(), default=True),
            pystray.MenuItem("Copy Permanent MCP URL", lambda icon, item: copy_to_clipboard(self.public_url or db_get("public_url"))),
            pystray.MenuItem("Copy Login PIN", lambda icon, item: copy_to_clipboard(db_get("login_pin"))),
            pystray.MenuItem("Switch Project Folder...", lambda icon, item: threading.Thread(target=self.trigger_folder_picker, daemon=True).start()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit HostelCode", lambda icon, item: self.shutdown()),
        )

        self.tray_icon = pystray.Icon("HostelCode", img, "HostelCode — Local MCP Bridge", menu)
        if blocking:
            self.tray_icon.run()
        else:
            threading.Thread(target=self.tray_icon.run, daemon=True).start()


def main() -> None:
    launcher = HostelCodeLauncher()
    launcher.native_bridge = None
    signal.signal(signal.SIGINT, lambda *_: launcher.shutdown())
    signal.signal(signal.SIGTERM, lambda *_: launcher.shutdown())

    launcher.start_server()
    launcher.start_tunnel()

    if desktop_window.is_native_webview2_available():
        launcher.run_tray(blocking=False)

        def _on_bridge(bridge) -> None:
            launcher.native_bridge = bridge
            mcp_server.web_panel_manager.attach_native_bridge(bridge)

        used_native = desktop_window.run_dual_webview_window(
            ide_url=UI_URL,
            initial_browser_url="https://gemini.google.com/",
            profile_dir=APP_DIR / "web_panel_profile",
            on_bridge_ready=_on_bridge,
            on_window_closed=launcher.shutdown,
        )
        if used_native:
            return

    print("[HostelCode] Tip: Run 'pip install pywebview' to enable true native embedded right-panel browser.", flush=True)
    open_dashboard()
    launcher.run_tray(blocking=True)


if __name__ == "__main__":
    main()
