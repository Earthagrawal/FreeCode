"""
Modular Native Companion Web Panel Manager for Unigravity.
- OS-aware window docking (Win32 ctypes on Windows, AppleScript bounds on macOS)
- Isolated persistent browser profile so Google OAuth / Gemini login & cookies work natively
- Strict URL validation & extensible host allowlist
- Configurable tab limit (default: 5) and dock settings
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote_plus, urlparse

from unigravity.server.memory import private_path, storage, write_private_file


DEFAULT_WEB_SETTINGS: dict[str, Any] = {
    "default_url": "https://gemini.google.com/",
    "max_tabs": 5,
}


def normalize_url(raw_url: str) -> str:
    text = (raw_url or "").strip()
    if not text:
        raise ValueError("URL or search query cannot be empty.")

    has_scheme = bool(re.match(r"^[a-zA-Z][\w+.-]*://", text))
    host = re.split(r"[:/?#]", text, 1)[0].lower()
    is_localhost = host in ("localhost", "127.0.0.1")
    domain = re.fullmatch(r"(?:[^\W_](?:[\w-]*[^\W_])?\.)+(?:[^\W\d_]{2,}|xn--[\w-]+)", host)
    ipv4 = re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", host)
    if not has_scheme and (any(c.isspace() for c in text) or not (is_localhost or domain or ipv4)):
        return f"https://www.google.com/search?q={quote_plus(text)}"

    url = text if has_scheme else (("http://" if is_localhost else "https://") + text)
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    is_local = host in ("127.0.0.1", "localhost")
    if scheme != "https" and not (scheme == "http" and is_local):
        raise ValueError("Only HTTPS URLs (or local http://localhost) are allowed.")
    if not host or any(c.isspace() for c in host):
        return f"https://www.google.com/search?q={quote_plus(text)}"
    if "@" not in parsed.netloc:
        parsed = parsed._replace(netloc=parsed.netloc.lower())
    if not parsed.path and (parsed.query or parsed.fragment):
        parsed = parsed._replace(path="/")
    return parsed.geturl()


def find_browser_executable() -> str | None:
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for exe in candidates:
        if exe and Path(exe).exists():
            return exe
    return None


class PlatformWindowDriver:
    """Base interface for OS-specific companion browser window positioning & lifecycle."""

    def find_window(self, pid: int, title_hint: str = "", prev_hwnds: set[int] | None = None) -> int | None:
        return None

    def dock_window(
        self,
        hwnd: int,
        x: int,
        y: int,
        w: int,
        h: int,
        parent_title: str = "Unigravity IDE",
        vx: int = 0,
        vy: int = 0,
        iw: int = 0,
        ih: int = 0,
    ) -> bool:
        return False

    def enforce_bounds(self) -> None:
        pass

    def set_visible(self, hwnd: int, visible: bool) -> None:
        pass

    def is_alive(self, hwnd: int) -> bool:
        return False


class Win32WindowDriver(PlatformWindowDriver):
    """Windows ctypes driver using user32.dll (SetParent + WS_CHILD + SetWindowPos)."""

    GWL_STYLE = -16
    GWL_EXSTYLE = -20
    WS_CHILD = 0x40000000
    WS_POPUP = 0x80000000
    WS_CLIPSIBLINGS = 0x04000000
    WS_CAPTION = 0x00C00000
    WS_BORDER = 0x00800000
    WS_THICKFRAME = 0x00040000
    WS_MINIMIZEBOX = 0x00020000
    WS_MAXIMIZEBOX = 0x00010000
    WS_SYSMENU = 0x00080000
    WS_EX_APPWINDOW = 0x00040000
    WS_EX_WINDOWEDGE = 0x00000100
    WS_EX_DLGMODALFRAME = 0x00000001
    SWP_NOACTIVATE = 0x0010
    SWP_SHOWWINDOW = 0x0040
    SWP_FRAMECHANGED = 0x0020
    SWP_NOZORDER = 0x0004
    SW_HIDE = 0
    SW_SHOWNA = 8
    MF_BYCOMMAND = 0x00000000
    SC_SIZE = 0xF000
    SC_MOVE = 0xF010
    SC_MINIMIZE = 0xF020
    SC_MAXIMIZE = 0xF030

    def __init__(self) -> None:
        from ctypes import wintypes

        self.user32 = ctypes.windll.user32
        self.wintypes = wintypes
        self._lock_target: tuple[int, int, int, int, int, int] | None = None  # (hwnd, parent, cx, cy, w, h)
        self._saved_styles: dict[int, tuple[int, int]] = {}
        try:
            # Ensure coordinates map 1:1 with physical DPI-scaled pixels
            self.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass
        self._set_ptr = getattr(self.user32, "SetWindowLongPtrW", self.user32.SetWindowLongW)
        self._set_ptr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        self._set_ptr.restype = ctypes.c_void_p

    def _window_class(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(128)
        self.user32.GetClassNameW(hwnd, buf, 128)
        return buf.value

    def get_chrome_hwnds(self) -> set[int]:
        return {hwnd for hwnd, _pid, _t in self._enum_top_windows() if self._window_class(hwnd) == "Chrome_WidgetWin_1"}

    def _enum_top_windows(self) -> list[tuple[int, int, str]]:
        results: list[tuple[int, int, str]] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(self.wintypes.BOOL, self.wintypes.HWND, self.wintypes.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not self.user32.IsWindowVisible(hwnd):
                return True
            length = self.user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            self.user32.GetWindowTextW(hwnd, buf, length + 1)
            pid = self.wintypes.DWORD()
            self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            results.append((int(hwnd), int(pid.value), buf.value))
            return True

        self.user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return results

    def find_window(self, pid: int, title_hint: str = "", prev_hwnds: set[int] | None = None) -> int | None:
        ide_hwnd = self.find_ide_window()
        wins = self._enum_top_windows()
        for hwnd, win_pid, _title in wins:
            if hwnd != ide_hwnd and pid and win_pid == pid:
                return hwnd
        if prev_hwnds is not None:
            for hwnd, _win_pid, _title in wins:
                if hwnd != ide_hwnd and hwnd not in prev_hwnds and self._window_class(hwnd) == "Chrome_WidgetWin_1":
                    return hwnd
        if title_hint:
            hint_low = title_hint.lower()
            for hwnd, _win_pid, title in wins:
                if hwnd != ide_hwnd and hint_low in title.lower():
                    return hwnd
        return None

    def find_ide_window(self) -> int | None:
        for hwnd, _pid, title in self._enum_top_windows():
            if "Unigravity IDE" in title:
                return hwnd
        return None

    def dock_window(
        self,
        hwnd: int,
        x: int,
        y: int,
        w: int,
        h: int,
        parent_title: str = "Unigravity IDE",
        vx: int = 0,
        vy: int = 0,
        iw: int = 0,
        ih: int = 0,
    ) -> bool:
        if not self.is_alive(hwnd):
            return False
        parent_hwnd = self.find_ide_window()
        if not parent_hwnd or parent_hwnd == hwnd:
            return False

        if hwnd not in self._saved_styles:
            self._saved_styles[hwnd] = (
                int(self.user32.GetWindowLongW(hwnd, self.GWL_STYLE)),
                int(self.user32.GetWindowLongW(hwnd, self.GWL_EXSTYLE)),
            )

        # Embed as a true Win32 child window so it moves with IDE and cannot float outside
        self.user32.SetParent(hwnd, parent_hwnd)
        style = int(self.user32.GetWindowLongW(hwnd, self.GWL_STYLE))
        strip_mask = (
            self.WS_POPUP | self.WS_CAPTION | self.WS_THICKFRAME
            | self.WS_MINIMIZEBOX | self.WS_MAXIMIZEBOX | self.WS_SYSMENU | self.WS_BORDER
        )
        new_style = (style & ~strip_mask) | self.WS_CHILD | self.WS_CLIPSIBLINGS
        if new_style != style:
            self.user32.SetWindowLongW(hwnd, self.GWL_STYLE, new_style)

        ex_style = int(self.user32.GetWindowLongW(hwnd, self.GWL_EXSTYLE))
        new_ex = ex_style & ~(self.WS_EX_APPWINDOW | self.WS_EX_WINDOWEDGE | self.WS_EX_DLGMODALFRAME)
        if new_ex != ex_style:
            self.user32.SetWindowLongW(hwnd, self.GWL_EXSTYLE, new_ex)

        # Disable system-menu move/size/min/max commands
        hmenu = self.user32.GetSystemMenu(hwnd, False)
        if hmenu:
            for cmd in (self.SC_MOVE, self.SC_SIZE, self.SC_MINIMIZE, self.SC_MAXIMIZE):
                self.user32.DeleteMenu(hmenu, cmd, self.MF_BYCOMMAND)

        if iw > 0 and ih > 0:
            crect = self.wintypes.RECT()
            self.user32.GetClientRect(parent_hwnd, ctypes.byref(crect))
            cx = max(0, (crect.right - iw) // 2) + int(vx)
            cy = max(0, crect.bottom - ih) + int(vy)
        else:
            pt = self.wintypes.POINT(int(x), int(y))
            self.user32.ScreenToClient(parent_hwnd, ctypes.byref(pt))
            cx, cy = int(pt.x), int(pt.y)
        cw, ch = max(120, int(w)), max(120, int(h))
        self._lock_target = (hwnd, parent_hwnd, cx, cy, cw, ch)

        flags = self.SWP_NOACTIVATE | self.SWP_SHOWWINDOW | self.SWP_FRAMECHANGED
        ok = self.user32.SetWindowPos(hwnd, 0, cx, cy, cw, ch, flags)
        return bool(ok)

    def enforce_bounds(self) -> None:
        target = self._lock_target
        if not target:
            return
        hwnd, parent_hwnd, cx, cy, cw, ch = target
        if not self.is_alive(hwnd) or not self.is_alive(parent_hwnd) or not self.user32.IsWindowVisible(hwnd):
            return
        rect = self.wintypes.RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return
        pt = self.wintypes.POINT(rect.left, rect.top)
        self.user32.ScreenToClient(parent_hwnd, ctypes.byref(pt))
        cur_w = rect.right - rect.left
        cur_h = rect.bottom - rect.top
        if pt.x != cx or pt.y != cy or cur_w != cw or cur_h != ch:
            self.user32.SetWindowPos(hwnd, 0, cx, cy, cw, ch, self.SWP_NOACTIVATE | self.SWP_NOZORDER)

    def set_visible(self, hwnd: int, visible: bool) -> None:
        if self.is_alive(hwnd):
            self.user32.ShowWindow(hwnd, self.SW_SHOWNA if visible else self.SW_HIDE)

    def is_alive(self, hwnd: int) -> bool:
        return bool(hwnd and self.user32.IsWindow(hwnd))


class MacWindowDriver(PlatformWindowDriver):
    """macOS AppleScript window bounds driver for companion Chromium/Edge app window."""

    def dock_window(
        self,
        hwnd: int,
        x: int,
        y: int,
        w: int,
        h: int,
        parent_title: str = "Unigravity IDE",
        vx: int = 0,
        vy: int = 0,
        iw: int = 0,
        ih: int = 0,
    ) -> bool:
        script = (
            'tell application "System Events" to tell first process whose unix id is '
            f'{hwnd} to set {{position of window 1, size of window 1}} to {{{{{x}, {y}}}, {{{w}, {h}}}}}'
        )
        res = subprocess.run(["osascript", "-e", script], capture_output=True, check=False)
        return res.returncode == 0


def create_window_driver() -> PlatformWindowDriver:
    sys_name = platform.system()
    if sys_name == "Windows":
        return Win32WindowDriver()
    if sys_name == "Darwin":
        return MacWindowDriver()
    return PlatformWindowDriver()


class WebPanelManager:
    """Manages right-panel browser tabs, allowed hosts, settings, and companion window hook."""

    def __init__(
        self,
        profile_dir: Path,
        db_get_fn: Callable[[str, str], str],
        db_set_fn: Callable[[str, str], None],
    ) -> None:
        self.profile_dir = profile_dir
        self._db_get = db_get_fn
        self._db_set = db_set_fn
        self.driver = create_window_driver()
        self.native_bridge: Any = None
        self.proc: subprocess.Popen | None = None
        self.hwnd: int | None = None
        self.current_url: str = ""
        self.last_bounds: dict[str, int] | None = None
        self.visible: bool = True
        self.tabs: list[dict[str, str]] = []
        self._history: dict[str, tuple[list[str], list[str]]] = {}
        self._bookmark_file = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Unigravity" / "bookmarks.json"
        self._bookmarks = []
        try:
            saved = json.loads(self._bookmark_file.read_bytes())
            if isinstance(saved, list):
                self._bookmarks = [u for u in saved if isinstance(u, str) and u.startswith(("https://", "http://"))]
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            print("[Unigravity] Could not read bookmarks.")
        self.active_tab_id: str | None = None
        self.generation = ""
        self._directory: Path | None = None
        self._dirty = False
        self._navigation = 0
        self._capture = None
        self._capture_chats = False
        self._capture_key = ""
        self._lock = threading.RLock()
        self._lock_stop = threading.Event()
        self._lock_thread: threading.Thread | None = None

    @staticmethod
    def _session_url(url: str) -> str:
        # The snapshot travels with a potentially untrusted folder. Only replay web
        # addresses, and never copy HTTP userinfo into project storage.
        if not url.lower().startswith(("http://", "https://")):
            return ""
        authority = urlparse(url).netloc
        return url.replace(authority, authority.rsplit("@", 1)[-1], 1) if "@" in authority else url

    @staticmethod
    def _tab(url: str) -> dict[str, str]:
        host = urlparse(url).hostname or "Site"
        title = host.split(".")[0].capitalize() if "." in host else host
        return {"id": f"tab-{secrets.token_hex(6)}", "url": url, "title": title}

    def switch_workspace(self, root: Path | None, generation: str) -> None:
        with self._lock:
            self._stop_capture()
            self.flush()
            running = self.is_running()
            if running:
                self.close_all()
            self.generation = generation
            self._capture_chats = False
            self._capture_key = ""
            self._history.clear()
            self._directory = None
            self._dirty = False
            settings = self.get_settings()
            urls = [settings["default_url"]] if root else []
            active = 0
            if root:
                try:
                    self._directory = storage(root, create=True)
                    path = private_path(self._directory / "browser-tabs.json")
                    if path.exists():
                        saved = json.loads(path.read_bytes())
                        items, index = saved["urls"], saved["active_index"]
                        if not isinstance(items, list) or not all(isinstance(u, str) for u in items):
                            raise ValueError("Invalid tab list")
                        urls = [url for item in items if (url := self._session_url(item))][:settings["max_tabs"]]
                        active = max(0, min(index, len(urls) - 1)) if isinstance(index, int) else 0
                        # A downloaded project must not be able to opt this user into capture.
                        key = saved.get("capture_key")
                        if isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key):
                            self._capture_key = key
                            self._capture_chats = self._db_get("capture:" + key, "") == "1"
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    print(f"[Unigravity] Browser session unavailable ({type(exc).__name__}).", flush=True)
            self.tabs = [self._tab(url) for url in urls]
            self.active_tab_id = self.tabs[active]["id"] if self.tabs else None
            if running and self.tabs:
                try:
                    self.launch_active()
                except (OSError, RuntimeError, ValueError) as exc:
                    print(f"[Unigravity] Cannot launch browser ({type(exc).__name__}).", flush=True)

    def apply(self, generation: str, action: Callable, *args: Any, **kwargs: Any) -> dict | None:
        with self._lock:
            if generation != self.generation:
                return None
            action(*args, **kwargs)
            return self.get_state()

    def _changed(self) -> None:
        self._dirty = True
        self.flush()

    def flush(self) -> None:
        with self._lock:
            if not self._dirty or not self._directory:
                return
            try:
                directory = private_path(self._directory, folder=True)
                path = private_path(directory / "browser-tabs.json")
                data = {"urls": [self._session_url(t["url"]) for t in self.tabs],
                        "active_index": next((i for i, t in enumerate(self.tabs) if t["id"] == self.active_tab_id), None)}
                if self._capture_key:
                    data["capture_key"] = self._capture_key
                write_private_file(path, json.dumps(data).encode())
                self._dirty = False
            except (OSError, ValueError) as exc:
                print(f"[Unigravity] Cannot save browser tabs ({type(exc).__name__}).", flush=True)

    def attach_native_bridge(self, bridge: Any) -> None:
        with self._lock:
            self.native_bridge = bridge
            bridge.on_new_tab = self._open_native_tab
            if self.tabs:
                self.launch_active()

    def _open_native_tab(self, url: str) -> None:
        # Popup URIs are never address-bar searches.
        if not url.startswith(("https://", "http://")):
            return
        with self._lock:
            if not self.is_embedded_mode() or not self.active_tab_id:
                return
            try:
                self.open_tab(url)
            except ValueError:
                return  # Unsupported URL or configured tab limit reached.

    def _on_native_url_change(self, navigation: int, tab_id: str | None, url: str, title: str) -> None:
        with self._lock:
            if navigation != self._navigation or tab_id != self.active_tab_id or not tab_id:
                return
            if not url.startswith(("http://", "https://")):
                return
            if url != self.current_url:
                self._stop_capture()
            self.current_url = url
            if self._capture_chats and self._capture is None:
                self._capture_chat(url)
            tab = next(t for t in self.tabs if t["id"] == tab_id)
            tab["title"] = (title or "").strip()[:24] or tab["title"]
            if tab["url"] != url:
                if not getattr(self.native_bridge, "replacing_url", False):
                    self._record_visit(tab, url)
                tab["url"] = url
                self._changed()

    def is_embedded_mode(self) -> bool:
        return bool(self.native_bridge and self.native_bridge.is_running())

    def _start_lock_loop(self) -> None:
        if self._lock_thread and self._lock_thread.is_alive():
            return
        self._lock_stop.clear()

        def _loop() -> None:
            while not self._lock_stop.is_set():
                if not self.visible or not self.hwnd or not self.driver.is_alive(self.hwnd):
                    break
                try:
                    self.driver.enforce_bounds()
                except Exception:
                    pass
                self._lock_stop.wait(0.06)

        self._lock_thread = threading.Thread(target=_loop, daemon=True)
        self._lock_thread.start()

    def _stop_lock_loop(self) -> None:
        self._lock_stop.set()

    def get_settings(self) -> dict[str, Any]:
        raw = self._db_get("web_panel_settings", "")
        cfg = dict(DEFAULT_WEB_SETTINGS)
        if raw:
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except Exception:
                pass
        cfg["max_tabs"] = max(1, min(20, int(cfg.get("max_tabs", 5))))
        return cfg

    def _stop_capture(self) -> None:
        if self._capture is not None:
            self._capture = None
            self.native_bridge.capture_chat("", None)

    def _capture_chat(self, url: str) -> None:
        self._stop_capture()
        if url != self.current_url or not self._directory or not self.is_embedded_mode():
            return
        match = re.fullmatch(
            r"https://(?:(gemini)\.google\.com/(?:u/\d+/)?app/|(chatgpt)\.com/(?:g/[\w-]+/)?c/|"
            r"(claude)\.ai/chat/)([a-zA-Z0-9_-]{1,100})/?(?:[?#].*)?", url)
        if not match:
            return
        provider = match[1] or match[2] or match[3]
        directory = self._directory
        filename = f"{provider}-{match[4]}.json"

        def save(turns, final=False):
            with self._lock:
                if self._capture is not save and not final:
                    return
                if not isinstance(turns, list) or not turns or not all(
                    isinstance(t, dict) and t.keys() == {"user", "assistant"}
                    and isinstance(t["user"], str) and t["user"]
                    and isinstance(t["assistant"], str) for t in turns
                ):
                    return
                try:
                    path = private_path(private_path(directory, folder=True) / filename)
                    # A long conversation can initially render only its last few turns.
                    if path.exists():
                        old = json.loads(path.read_bytes())
                        if old == turns or len(old) > len(turns):
                            return
                        if len(old) == len(turns) and isinstance(old[-1], dict):
                            previous = old[-1].get("assistant")
                            if (old[-1].get("user") == turns[-1]["user"] and isinstance(previous, str)
                                    and previous.startswith(turns[-1]["assistant"])):
                                return
                    write_private_file(path, json.dumps(turns, ensure_ascii=False).encode())
                except (OSError, ValueError, TypeError):
                    if self._capture is save:
                        self._stop_capture()

        self._capture = save
        self.native_bridge.capture_chat(url, save)

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = self.get_settings()
        if "capture_chats" in patch:
            if not self._directory or not self.is_embedded_mode():
                return cfg
            self._capture_key = self._capture_key or secrets.token_hex(16)
            enabled = patch["capture_chats"] is True
            self._db_set("capture:" + self._capture_key, "1" if enabled else "0")
            self._capture_chats = enabled
            self._changed()
            self._capture_chat(self.current_url if self._capture_chats else "")
            return cfg
        if "capture_url" in patch:
            self._capture_chat(str(patch["capture_url"]))
            return cfg
        if "max_tabs" in patch:
            val = int(patch["max_tabs"])
            if val < 1 or val > 20:
                raise ValueError("Tab limit must be between 1 and 20.")
            cfg["max_tabs"] = val
        if "default_url" in patch:
            cfg["default_url"] = normalize_url(str(patch["default_url"]))
        self._db_set("web_panel_settings", json.dumps(cfg))
        return cfg

    def is_running(self) -> bool:
        if self.is_embedded_mode():
            return True
        if self.proc and self.proc.poll() is None:
            return True
        if self.hwnd and self.driver.is_alive(self.hwnd):
            return True
        return False

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return self._state()

    def _state(self) -> dict[str, Any]:
        embedded = self.is_embedded_mode()
        back, forward = self._history.get(self.active_tab_id, ([], []))
        return {
            "can_back": bool(back),
            "can_forward": bool(forward),
            "bookmarks": self._bookmarks.copy(),
            "os": platform.system(),
            "mode": "embedded" if embedded else "companion",
            "running": self.is_running(),
            "docked": True if embedded else bool(self.hwnd and self.driver.is_alive(self.hwnd)),
            "visible": self.visible,
            "settings": self.get_settings(),
            "generation": self.generation,
            "capturing": self._capture_chats or self._capture is not None,
            "capture_available": embedded and self._directory is not None,
            "tabs": [t.copy() for t in self.tabs],
            "active_tab_id": self.active_tab_id,
        }

    def open_tab(self, raw_url: str, *, launch: bool = True) -> dict[str, Any]:
        cfg = self.get_settings()
        url = normalize_url(raw_url)
        if len(self.tabs) >= cfg["max_tabs"]:
            raise ValueError(f"Tab limit reached ({len(self.tabs)}/{cfg['max_tabs']}).")
        tab = self._tab(url)
        self.tabs.append(tab)
        self.active_tab_id = tab["id"]
        self._changed()
        if launch:
            self.launch_or_navigate(url)
        return self.get_state()

    def _record_visit(self, tab, url):
        old = tab["url"]
        if old == url or (not urlparse(old).path and url == old + "/"):
            return
        back, forward = self._history.setdefault(tab["id"], ([], []))
        back.append(old)
        del back[:-100]
        forward.clear()

    def toolbar(self, command: str) -> None:
        if not self.active_tab_id:
            return
        tab = next(t for t in self.tabs if t["id"] == self.active_tab_id)
        if command == "bookmark":
            url = self._session_url(tab["url"])
            saved = self._bookmarks.copy()
            if url in saved:
                saved.remove(url)
            else:
                saved.insert(0, url)
            try:
                self._bookmark_file.parent.mkdir(parents=True, exist_ok=True)
                write_private_file(self._bookmark_file, json.dumps(saved).encode())
            except OSError as exc:
                raise RuntimeError("Could not save bookmarks.") from exc
            self._bookmarks = saved
        elif command == "reload":
            if self.is_embedded_mode():
                self.native_bridge.reload()
            else:
                self.launch_active()
        elif command in ("back", "forward"):
            back, forward = self._history.get(tab["id"], ([], []))
            source, target = (back, forward) if command == "back" else (forward, back)
            if source:
                target.append(tab["url"])
                self._load_tab(tab, source.pop())
        else:
            raise ValueError("Unknown toolbar action.")

    def _load_tab(self, tab, url):
        tab["url"] = url
        tab["title"] = (urlparse(url).hostname or "Site").split(".")[0].capitalize()
        self._changed()
        self.launch_or_navigate(url)

    def navigate_active(self, raw_url: str) -> dict[str, Any]:
        if not self.tabs:
            return self.open_tab(raw_url)
        url = normalize_url(raw_url)
        tab = next(t for t in self.tabs if t["id"] == self.active_tab_id)
        self._record_visit(tab, url)
        self._load_tab(tab, url)
        return self.get_state()

    def activate_tab(self, tab_id: str) -> dict[str, Any]:
        for t in self.tabs:
            if t["id"] == tab_id:
                self.active_tab_id = tab_id
                self._changed()
                self.launch_or_navigate(t["url"])
                return self.get_state()
        raise ValueError("Tab not found.")

    def move_tab(self, tab_id: str, target_id: str) -> dict[str, Any]:
        ids = [tab["id"] for tab in self.tabs]
        if tab_id not in ids or target_id not in ids:
            raise ValueError("Tab not found.")
        self.tabs.insert(ids.index(target_id), self.tabs.pop(ids.index(tab_id)))
        self._changed()
        return self.get_state()

    def close_tab(self, tab_id: str) -> dict[str, Any]:
        idx = next((i for i, t in enumerate(self.tabs) if t["id"] == tab_id), -1)
        if idx == -1:
            raise ValueError("Tab not found.")
        self.tabs.pop(idx)
        self._history.pop(tab_id, None)
        if self.active_tab_id == tab_id:
            next_tab = self.tabs[min(idx, len(self.tabs) - 1)] if self.tabs else None
            self.active_tab_id = next_tab["id"] if next_tab else None
            self._changed()
            if not next_tab:
                self.close_all()
            elif self.is_running():
                self.launch_or_navigate(next_tab["url"])
        else:
            self._changed()
        return self.get_state()

    def _dock_last(self) -> bool:
        if not self.hwnd or not self.last_bounds:
            return False
        b = self.last_bounds
        if self.driver.dock_window(self.hwnd, b["x"], b["y"], b["w"], b["h"], vx=b["vx"], vy=b["vy"], iw=b["iw"], ih=b["ih"]):
            self._start_lock_loop()
            return True
        return False

    def launch_active(self) -> dict[str, Any]:
        if not self.tabs:
            return self.open_tab(self.get_settings()["default_url"])
        tab = next(t for t in self.tabs if t["id"] == self.active_tab_id)
        self.launch_or_navigate(tab["url"])
        return self.get_state()

    def launch_or_navigate(self, url: str) -> bool:
        self._stop_capture()
        if self.is_embedded_mode():
            self.current_url = url
            self.visible = True
            self._navigation += 1
            navigation, tab_id = self._navigation, self.active_tab_id
            self.native_bridge.navigate(url, lambda source, title: self._on_native_url_change(
                navigation, tab_id, source, title))
            if self.last_bounds:
                b = self.last_bounds
                self.native_bridge.set_bounds(b["vx"], b["vy"], b["w"], b["h"])
            self.native_bridge.set_visible(True)
            return True

        if self.is_running() and self.current_url == url:
            self.set_visibility(True)
            self._dock_last()
            return True

        exe = find_browser_executable()
        if not exe:
            raise RuntimeError("Microsoft Edge or Google Chrome not found on this machine.")

        self.close_all()
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        prev_hwnds = self.driver.get_chrome_hwnds() if hasattr(self.driver, "get_chrome_hwnds") else None
        cmd = [
            exe,
            f"--user-data-dir={self.profile_dir}",
            f"--app={url}",
            "--new-window",
            "--no-first-run",
        ]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.current_url = url
        self.visible = True

        if platform.system() == "Windows":
            for _ in range(25):
                hwnd = self.driver.find_window(self.proc.pid, prev_hwnds=prev_hwnds)
                if hwnd:
                    self.hwnd = hwnd
                    break
                time.sleep(0.12)
        elif platform.system() == "Darwin":
            self.hwnd = self.proc.pid

        self._dock_last()
        return True

    def update_bounds(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        vx: int = 0,
        vy: int = 0,
        iw: int = 0,
        ih: int = 0,
    ) -> dict[str, Any]:
        self.last_bounds = {
            "x": int(x), "y": int(y), "w": int(w), "h": int(h),
            "vx": int(vx), "vy": int(vy), "iw": int(iw), "ih": int(ih),
        }
        if self.is_embedded_mode():
            if not self.visible or not self.tabs:
                self.native_bridge.set_visible(False)
                return {"docked": False}
            ok = self.native_bridge.set_bounds(int(vx), int(vy), int(w), int(h))
            self.native_bridge.set_visible(True)
            return {"docked": ok}
        if not self.visible:
            return {"docked": False}
        if self.proc and self.proc.poll() is None and (not self.hwnd or not self.driver.is_alive(self.hwnd)):
            self.hwnd = self.driver.find_window(self.proc.pid)
        if self.hwnd and self.driver.is_alive(self.hwnd):
            return {"docked": self._dock_last()}
        return {"docked": False}

    def set_visibility(self, visible: bool) -> None:
        self.visible = bool(visible)
        if self.is_embedded_mode():
            self.native_bridge.set_visible(self.visible and bool(self.tabs))
            return
        if not self.visible:
            self._stop_lock_loop()
        if self.hwnd:
            self.driver.set_visible(self.hwnd, self.visible)
            if self.visible:
                self._dock_last()

    def close_all(self) -> None:
        self._stop_capture()
        self.flush()
        self._navigation += 1
        self.current_url = ""
        self._stop_lock_loop()
        if self.is_embedded_mode():
            self.native_bridge.close_browser_content()
            return
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None
        self.hwnd = None
        self.current_url = ""
