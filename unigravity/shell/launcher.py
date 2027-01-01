"""
Unigravity Unified Desktop Launcher (Dev + Standalone PyInstaller .exe)
- Runs FastAPI MCP server in-process on 127.0.0.1:8766 (no Python install needed in .exe)
- Launches & supervises unigravity-tunnel.exe (:443) from the app folder
- Captures the permanent .ts.net/mcp URL from tunnel stdout and saves it to SQLite
- Runs a one-time public /health check and shows a Windows tray notification
- Opens the Unigravity IDE in native Dual-WebView2 (fallback: Edge/Chrome --app)
- Provides a System Tray icon (Open IDE, Copy URL, Copy PIN, Switch Folder, Quit)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import sys
import subprocess
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from unigravity.config import (
    APP_DIR,
    ICON_PNG_FILE,
    LOCAL_BASE,
    PORT,
    TUNNEL_EXE,
    UI_URL,
    WEB_PANEL_PROFILE_DIR,
)
import server as server_app_mod
from unigravity.server.db import db_get, db_set
from unigravity.shell import desktop_window, execution

URL_PATTERN = re.compile(r"https://[a-zA-Z0-9.-]+\.ts\.net/mcp")
LOGIN_URL_PATTERN = re.compile(r"https://login\.tailscale\.com/\S+")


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
    """Open the Unigravity UI in frameless app mode (Edge/Chrome) or default browser."""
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
            subprocess.run(
                ["clip"],
                input=text.encode("utf-8"),
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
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


class UnigravityLauncher:
    def __init__(self) -> None:
        self.uvicorn_server: uvicorn.Server | None = None
        self.tunnel_proc: subprocess.Popen | None = None
        self.sign_in_url = ""
        self.public_url: str = db_get("public_url", "")
        self.tray_icon = None
        self.native_bridge = None
        self.stop_event = threading.Event()
        self.health_notified = False
        self.had_tunnel = bool(self.public_url)
        self.retry_lock = threading.Lock()

    def setup_state(self):
        if not TUNNEL_EXE.exists():
            return "missing"
        if self.tunnel_proc and self.tunnel_proc.poll() is not None:
            return "stopped"
        if self.sign_in_url:
            return "signin"
        return "running" if self.public_url else "starting"

    def retry_tunnel(self):
        with self.retry_lock:
            if self.setup_state() == "stopped" and not self.stop_event.is_set():
                self.health_notified = False
                self.start_tunnel()

    def notify(self, title: str, message: str) -> None:
        print(f"[Unigravity] {title}: {message}", flush=True)
        if self.tray_icon is not None:
            try:
                self.tray_icon.notify(message, title)
            except Exception:
                pass

    def start_server(self) -> None:
        server_app_mod.register_shutdown_callback(self.shutdown)
        if is_local_server_up():
            print(f"[Unigravity] Reusing already-running server on {LOCAL_BASE}", flush=True)
            return

        config = uvicorn.Config(
            server_app_mod.app,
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
            print(f"[Unigravity] Warning: {TUNNEL_EXE.name} not found. Running local-only.", flush=True)
            return
        if is_tunnel_running():
            print(f"[Unigravity] Reusing already-running {TUNNEL_EXE.name}", flush=True)
            if self.public_url:
                threading.Thread(target=self._one_time_health_check, daemon=True).start()
            return

        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.public_url = ""
        db_set("public_url", "")
        db_set("tunnel_live", "0")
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
            print("[tunnel]", LOGIN_URL_PATTERN.sub("[sign-in link]", text), flush=True)

            lm = LOGIN_URL_PATTERN.search(text)
            if lm:
                self.sign_in_url = lm.group(0)
                if not login_opened:
                    login_opened = True
                    self.notify("Tailscale Sign-In Needed", "Opening Tailscale login page in your browser...")
                    self.open_sign_in()

            um = URL_PATTERN.search(text)
            if um:
                self.sign_in_url = ""
                self.public_url = um.group(0)
                db_set("public_url", self.public_url)
                db_set("tunnel_live", "0")
                threading.Thread(target=self._one_time_health_check, daemon=True).start()

        if proc is not self.tunnel_proc:
            return
        self.sign_in_url = ""
        if not self.stop_event.is_set():
            db_set("tunnel_live", "0")
            self.notify("Tunnel stopped", "The editor is still available locally.")

    def open_sign_in(self) -> None:
        if not self.sign_in_url:
            self.notify("Unigravity", "No tunnel sign-in is pending.")
            return
        try:
            if webbrowser.open(self.sign_in_url):
                return
        except (OSError, webbrowser.Error):
            pass
        self.notify("Tunnel sign-in", "Use the tray menu to retry opening the login page.")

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
                        self.notify("Unigravity is Live", f"URL ready: {self.public_url}")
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
        if self.native_bridge is not None and self.native_bridge.is_running():
            # Keep the file service running until FormClosed calls us back.
            self.native_bridge.close_window()
            return
        self.stop_event.set()
        execution.stop()
        db_set("tunnel_live", "0")
        try:
            server_app_mod.web_panel_manager.close_all()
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

    def open_or_focus_ui(self) -> None:
        if self.native_bridge is not None and self.native_bridge.is_running():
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
            print("[Unigravity] pystray/Pillow not installed — running in console mode (Press Ctrl+C to quit).")
            print(f"[Unigravity] Dashboard: {UI_URL}")
            try:
                while not self.stop_event.is_set():
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
            finally:
                self.shutdown()
            return

        if ICON_PNG_FILE.exists():
            img = Image.open(ICON_PNG_FILE).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
        else:
            img = Image.new("RGBA", (64, 64), (18, 17, 19, 255))
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(0, 122, 204, 255))
            draw.ellipse((40, 10, 54, 24), fill=(74, 222, 128, 255))
            draw.rectangle((16, 20, 24, 46), fill=(255, 255, 255, 255))
            draw.rectangle((34, 20, 42, 46), fill=(255, 255, 255, 255))
            draw.rectangle((24, 30, 34, 36), fill=(255, 255, 255, 255))

        menu = pystray.Menu(
            pystray.MenuItem("Open Unigravity IDE", lambda icon, item: self.open_or_focus_ui(), default=True),
            pystray.MenuItem(
                "Open Tailscale sign-in", lambda icon, item: self.open_sign_in(),
            ),
            pystray.MenuItem(
                "Copy Permanent MCP URL",
                lambda icon, item: copy_to_clipboard(self.public_url or db_get("public_url")),
            ),
            pystray.MenuItem("Copy Login PIN", lambda icon, item: copy_to_clipboard(db_get("login_pin"))),
            pystray.MenuItem(
                "Switch Project Folder...",
                lambda icon, item: threading.Thread(target=self.trigger_folder_picker, daemon=True).start(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Unigravity", lambda icon, item: self.shutdown()),
        )

        self.tray_icon = pystray.Icon("Unigravity", img, "Unigravity — Local MCP Bridge", menu)
        if blocking:
            self.tray_icon.run()
        else:
            threading.Thread(target=self.tray_icon.run, daemon=True).start()


def run_workbench(*, empty: bool = False) -> int:
    """Start the V3 desktop editor against the local MCP mount without starting a tunnel."""
    root = APP_DIR / "workbench"
    launcher = UnigravityLauncher()
    launcher.start_server()
    try:
        with urllib.request.urlopen(f"{LOCAL_BASE}/health", timeout=3) as response:
            state = json.load(response)
        if state.get("app") != "Unigravity":
            raise RuntimeError(f"Unexpected service on {LOCAL_BASE}")
        if getattr(sys, "frozen", False):
            editor = APP_DIR / "editor" / "Unigravity.exe"
            args = [str(editor), "--new-window", "--wait"]
            if not empty:
                args.extend(["--folder-uri", Path(state["workspace"]).as_uri()])
            env = dict(os.environ, UNIGRAVITY_PORT=str(PORT))
            return subprocess.call(args, cwd=editor.parent, env=env)
        args = [str(root / ".build" / "electron" / "Unigravity.exe"), ".",
                "--new-window", "--disable-extension=vscode.vscode-api-tests"]
        if not empty:
            args.extend(["--folder-uri", Path(state["workspace"]).as_uri()])
        env = dict(os.environ, NODE_ENV="development", VSCODE_DEV="1", VSCODE_CLI="1",
                   UNIGRAVITY_PORT=str(PORT))
        return subprocess.call(args, cwd=root, env=env)
    finally:
        if launcher.uvicorn_server is not None:
            execution.stop()
            launcher.uvicorn_server.should_exit = True


def main() -> None:
    launcher = UnigravityLauncher()
    signal.signal(signal.SIGINT, lambda *_: launcher.shutdown())
    signal.signal(signal.SIGTERM, lambda *_: launcher.shutdown())

    server_app_mod.app.state.tunnel = launcher
    launcher.start_server()
    if launcher.uvicorn_server is not None:
        execution.start()
    launcher.start_tunnel()

    if desktop_window.is_native_webview2_available():
        launcher.run_tray(blocking=False)

        def _on_bridge(bridge) -> None:
            launcher.native_bridge = bridge
            server_app_mod.web_panel_manager.attach_native_bridge(bridge)

        used_native = desktop_window.run_dual_webview_window(
            ide_url=UI_URL,
            profile_dir=WEB_PANEL_PROFILE_DIR,
            on_bridge_ready=_on_bridge,
            on_window_closed=launcher.shutdown,
        )
        if used_native:
            return

    print("[Unigravity] Tip: Run 'pip install pywebview' to enable true native embedded right-panel browser.", flush=True)
    open_dashboard()
    launcher.run_tray(blocking=True)
