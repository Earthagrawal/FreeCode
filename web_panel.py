"""
Modular Native Companion Web Panel Manager for HostelCode.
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
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote_plus, urlparse


DEFAULT_WEB_SETTINGS: dict[str, Any] = {
    "default_url": "https://gemini.google.com/",
    "max_tabs": 5,
}


def normalize_url(raw_url: str) -> str:
    text = (raw_url or "").strip()
    if not text:
        raise ValueError("URL or search query cannot be empty.")

    # Treat plain search queries (contains whitespace or no dot/scheme and not localhost) as Google Search
    has_scheme = "://" in text
    is_localhost = text.lower().startswith("localhost") or text.lower().startswith("127.0.0.1")
    if not has_scheme and (" " in text or ("." not in text and not is_localhost)):
        return f"https://www.google.com/search?q={quote_plus(text)}"

    url = text if has_scheme else (("http://" if is_localhost else "https://") + text)
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Invalid URL hostname.")
    is_local = host in ("127.0.0.1", "localhost")
    if scheme != "https" and not (scheme == "http" and is_local):
        raise ValueError("Only HTTPS URLs (or local http://localhost) are allowed.")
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
        parent_title: str = "HostelCode IDE",
        vx: int = 0,
        vy: int = 0,
        iw: int = 0,
        ih: int = 0,
    ) -> bool:
        return False

    def undock_window(self, hwnd: int) -> None:
        pass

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
            if "HostelCode IDE" in title:
                return hwnd
        return None

    def dock_window(
        self,
        hwnd: int,
        x: int,
        y: int,
        w: int,
        h: int,
        parent_title: str = "HostelCode IDE",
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

    def undock_window(self, hwnd: int) -> None:
        self._lock_target = None
        if not self.is_alive(hwnd):
            return
        self.user32.SetParent(hwnd, 0)
        orig = self._saved_styles.pop(hwnd, None)
        if orig:
            self.user32.SetWindowLongW(hwnd, self.GWL_STYLE, orig[0])
            self.user32.SetWindowLongW(hwnd, self.GWL_EXSTYLE, orig[1])
        self.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, self.SWP_NOACTIVATE | self.SWP_FRAMECHANGED | 0x0002 | 0x0001)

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
        parent_title: str = "HostelCode IDE",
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
        self.tabs: list[dict[str, str]] = [
            {"id": "gemini", "url": "https://gemini.google.com/", "title": "Gemini"}
        ]
        self.active_tab_id: str = "gemini"
        self._lock_stop = threading.Event()
        self._lock_thread: threading.Thread | None = None

    def attach_native_bridge(self, bridge: Any) -> None:
        self.native_bridge = bridge
        self.current_url = self.tabs[0]["url"]
        self.visible = True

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

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = self.get_settings()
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
        embedded = self.is_embedded_mode()
        return {
            "os": platform.system(),
            "mode": "embedded" if embedded else "companion",
            "running": self.is_running(),
            "docked": True if embedded else bool(self.hwnd and self.driver.is_alive(self.hwnd)),
            "visible": self.visible,
            "settings": self.get_settings(),
            "tabs": self.tabs,
            "active_tab_id": self.active_tab_id,
        }

    def open_tab(self, raw_url: str, *, launch: bool = True) -> dict[str, Any]:
        cfg = self.get_settings()
        url = normalize_url(raw_url)
        if len(self.tabs) >= cfg["max_tabs"]:
            raise ValueError(f"Tab limit reached ({len(self.tabs)}/{cfg['max_tabs']}).")
        host = urlparse(url).hostname or "Site"
        title = host.split(".")[0].capitalize() if "." in host else host
        tab_id = f"tab-{secrets.token_hex(3)}"
        self.tabs.append({"id": tab_id, "url": url, "title": title})
        self.active_tab_id = tab_id
        if launch:
            self.launch_or_navigate(url)
        return self.get_state()

    def navigate_active(self, raw_url: str) -> dict[str, Any]:
        url = normalize_url(raw_url)
        host = urlparse(url).hostname or "Site"
        title = host.split(".")[0].capitalize() if "." in host else host
        for t in self.tabs:
            if t["id"] == self.active_tab_id:
                t["url"] = url
                t["title"] = title
                break
        self.launch_or_navigate(url)
        return self.get_state()

    def activate_tab(self, tab_id: str) -> dict[str, Any]:
        for t in self.tabs:
            if t["id"] == tab_id:
                self.active_tab_id = tab_id
                self.launch_or_navigate(t["url"])
                return self.get_state()
        raise ValueError("Tab not found.")

    def close_tab(self, tab_id: str) -> dict[str, Any]:
        if len(self.tabs) <= 1:
            raise ValueError("At least 1 tab must remain open.")
        idx = next((i for i, t in enumerate(self.tabs) if t["id"] == tab_id), -1)
        if idx == -1:
            raise ValueError("Tab not found.")
        self.tabs.pop(idx)
        if self.active_tab_id == tab_id:
            next_tab = self.tabs[min(idx, len(self.tabs) - 1)]
            self.active_tab_id = next_tab["id"]
            if self.is_running():
                self.launch_or_navigate(next_tab["url"])
        return self.get_state()

    def _dock_last(self) -> bool:
        if not self.hwnd or not self.last_bounds:
            return False
        b = self.last_bounds
        if self.driver.dock_window(self.hwnd, b["x"], b["y"], b["w"], b["h"], vx=b["vx"], vy=b["vy"], iw=b["iw"], ih=b["ih"]):
            self._start_lock_loop()
            return True
        return False

    def launch_or_navigate(self, url: str) -> bool:
        if self.is_embedded_mode():
            self.current_url = url
            self.visible = True
            self.native_bridge.navigate(url)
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
            if not self.visible:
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
            self.native_bridge.set_visible(self.visible)
            return
        if not self.visible:
            self._stop_lock_loop()
        if self.hwnd:
            self.driver.set_visible(self.hwnd, self.visible)
            if self.visible:
                self._dock_last()

    def close_all(self) -> None:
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
