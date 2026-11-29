"""
True Dual-WebView2 Native Desktop Host for HostelCode (Windows).
Hosts TWO real Microsoft Edge WebView2 controls inside ONE native WinForms window:
  1. ide_view     (Dock=Fill)  -> http://127.0.0.1:8766/ui (Explorer, Editor, Bottom Panel, Right Header)
  2. browser_view (Child Rect) -> Live Gemini / ChatGPT / Any URL strictly clipped inside #webDockHost
Zero floating windows, zero X-Frame-Options blocks, persistent Google Login cookies.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
from pathlib import Path
from typing import Callable


def _find_webview2_dll_dir() -> Path | None:
    """Locate Microsoft.Web.WebView2.WinForms.dll bundled inside pywebview."""
    try:
        import webview
        pkg_dir = Path(webview.__file__).resolve().parent
        candidates = [
            pkg_dir / "lib",
            pkg_dir / "lib" / "x64",
            pkg_dir / "lib" / "runtimes" / "win-x64" / "native",
        ]
        for d in candidates:
            if (d / "Microsoft.Web.WebView2.WinForms.dll").exists():
                return d
        for found in pkg_dir.rglob("Microsoft.Web.WebView2.WinForms.dll"):
            return found.parent
    except Exception:
        pass
    return None


def _enable_dark_titlebar(hwnd: int) -> None:
    try:
        dwmapi = ctypes.windll.dwmapi
        val = ctypes.c_int(1)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win11 / Win10 20H1+), fallback 19
        res = dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
        if res != 0:
            dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


def is_native_webview2_available() -> bool:
    if os.name != "nt":
        return False
    return _find_webview2_dll_dir() is not None


class NativeWebBridge:
    """Thread-safe controller bridging FastAPI /api/web-panel/* to the embedded right-pane WebView2."""

    def __init__(self, form, browser_view, profile_dir: Path) -> None:
        self.form = form
        self.browser_view = browser_view
        self.profile_dir = profile_dir
        self._ready = False
        self._pending_url: str | None = None
        self._visible = False
        self._bounds = (0, 0, 0, 0)  # (vx, vy, w, h)
        self._alive = True

    def _invoke(self, fn: Callable[[], None]) -> None:
        if not self._alive or self.form.IsDisposed:
            return
        try:
            from System import Action
            if self.form.InvokeRequired:
                self.form.BeginInvoke(Action(fn))
            else:
                fn()
        except Exception:
            pass

    def mark_ready(self) -> None:
        self._ready = True
        if self._pending_url:
            url = self._pending_url
            self._pending_url = None
            self.navigate(url)
        if self._visible and self._bounds[2] > 60 and self._bounds[3] > 60:
            self.set_bounds(*self._bounds)
            self.set_visible(True)

    def is_running(self) -> bool:
        return self._alive and not self.form.IsDisposed

    def navigate(self, url: str) -> None:
        def _do() -> None:
            if not self._ready or self.browser_view.CoreWebView2 is None:
                self._pending_url = url
                return
            try:
                self.browser_view.CoreWebView2.Navigate(url)
                if self._visible:
                    self.browser_view.Visible = True
                    self.browser_view.BringToFront()
            except Exception:
                pass

        self._invoke(_do)

    def set_bounds(self, vx: int, vy: int, w: int, h: int) -> bool:
        self._bounds = (int(vx), int(vy), max(0, int(w)), max(0, int(h)))

        def _do() -> None:
            x, y, bw, bh = self._bounds
            if bw < 60 or bh < 60:
                self.browser_view.Visible = False
                return
            from System.Drawing import Point, Size
            self.browser_view.Location = Point(x, y)
            self.browser_view.Size = Size(bw, bh)
            if self._visible:
                self.browser_view.Visible = True
                self.browser_view.BringToFront()

        self._invoke(_do)
        return True

    def set_visible(self, visible: bool) -> None:
        self._visible = bool(visible)

        def _do() -> None:
            show = self._visible and self._bounds[2] >= 60 and self._bounds[3] >= 60
            self.browser_view.Visible = show
            if show:
                self.browser_view.BringToFront()

        self._invoke(_do)

    def close_browser_content(self) -> None:
        self._visible = False

        def _do() -> None:
            self.browser_view.Visible = False
            try:
                if self._ready and self.browser_view.CoreWebView2 is not None:
                    self.browser_view.CoreWebView2.Navigate("about:blank")
            except Exception:
                pass

        self._invoke(_do)

    def focus_window(self) -> None:
        def _do() -> None:
            from System.Windows.Forms import FormWindowState
            if self.form.WindowState == FormWindowState.Minimized:
                self.form.WindowState = FormWindowState.Normal
            self.form.Show()
            self.form.Activate()

        self._invoke(_do)

    def close_window(self) -> None:
        self._alive = False

        def _do() -> None:
            try:
                self.form.Close()
            except Exception:
                pass

        self._invoke(_do)


def run_dual_webview_window(
    ide_url: str,
    initial_browser_url: str,
    profile_dir: Path,
    on_bridge_ready: Callable[[NativeWebBridge], None],
    on_window_closed: Callable[[], None],
) -> bool:
    """
    Create and run the single native WinForms window containing both WebView2 panes.
    Blocks on the WinForms UI message loop until the window is closed.
    Returns False if WebView2 / pythonnet is unavailable so caller can fall back.
    """
    dll_dir = _find_webview2_dll_dir()
    if dll_dir is None:
        return False

    try:
        # Ensure per-monitor DPI awareness so CSS rect * devicePixelRatio maps 1:1 to WinForms client pixels
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass

        import clr  # type: ignore

        sys.path.insert(0, str(dll_dir))
        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        clr.AddReference(str(dll_dir / "Microsoft.Web.WebView2.Core.dll"))
        clr.AddReference(str(dll_dir / "Microsoft.Web.WebView2.WinForms.dll"))

        from Microsoft.Web.WebView2.Core import CoreWebView2Environment  # type: ignore
        from Microsoft.Web.WebView2.WinForms import WebView2  # type: ignore
        from System.Drawing import Color, Point, Size  # type: ignore
        from System.Threading import ApartmentState, Thread as NetThread, ThreadStart  # type: ignore
        from System.Windows.Forms import (  # type: ignore
            Application,
            DockStyle,
            Form,
            FormWindowState,
        )
    except Exception as exc:
        print(f"[HostelCode] Native WebView2 unavailable ({exc}); falling back to browser app mode.", flush=True)
        return False

    def _sta_main() -> None:
        Application.EnableVisualStyles()

        form = Form()
        form.Text = "HostelCode IDE — Local AI Bridge"
        form.BackColor = Color.FromArgb(20, 20, 22)
        form.Size = Size(1440, 900)
        form.WindowState = FormWindowState.Maximized

        ide_profile = profile_dir.parent / "ide_webview_profile"
        ide_profile.mkdir(parents=True, exist_ok=True)
        profile_dir.mkdir(parents=True, exist_ok=True)

        ide_view = WebView2()
        ide_view.Dock = DockStyle.Fill
        ide_view.DefaultBackgroundColor = Color.FromArgb(20, 20, 22)

        browser_view = WebView2()
        browser_view.Location = Point(0, 0)
        browser_view.Size = Size(10, 10)
        browser_view.Visible = False
        browser_view.DefaultBackgroundColor = Color.FromArgb(24, 24, 27)

        form.Controls.Add(ide_view)
        form.Controls.Add(browser_view)
        browser_view.BringToFront()

        bridge = NativeWebBridge(form, browser_view, profile_dir)
        on_bridge_ready(bridge)

        def _on_ide_init(_sender, _args) -> None:
            try:
                ide_view.CoreWebView2.Settings.AreDefaultContextMenusEnabled = True
                ide_view.CoreWebView2.Navigate(ide_url)
            except Exception:
                pass

        def _on_browser_init(_sender, _args) -> None:
            try:
                browser_view.CoreWebView2.Settings.AreDefaultContextMenusEnabled = True
                bridge.mark_ready()
                if initial_browser_url:
                    bridge.navigate(initial_browser_url)
            except Exception:
                pass

        ide_view.CoreWebView2InitializationCompleted += _on_ide_init
        browser_view.CoreWebView2InitializationCompleted += _on_browser_init

        def _on_shown(_sender, _args) -> None:
            _enable_dark_titlebar(int(form.Handle.ToInt64()))
            try:
                ide_env_task = CoreWebView2Environment.CreateAsync(None, str(ide_profile), None)
                ide_env_task.GetAwaiter().OnCompleted(
                    lambda: ide_view.EnsureCoreWebView2Async(ide_env_task.Result)
                )
            except Exception:
                ide_view.EnsureCoreWebView2Async(None)

            try:
                web_env_task = CoreWebView2Environment.CreateAsync(None, str(profile_dir), None)
                web_env_task.GetAwaiter().OnCompleted(
                    lambda: browser_view.EnsureCoreWebView2Async(web_env_task.Result)
                )
            except Exception:
                browser_view.EnsureCoreWebView2Async(None)

        def _on_closed(_sender, _args) -> None:
            bridge._alive = False
            on_window_closed()

        form.Shown += _on_shown
        form.FormClosed += _on_closed
        Application.Run(form)

    sta_thread = NetThread(ThreadStart(_sta_main))
    sta_thread.SetApartmentState(ApartmentState.STA)
    sta_thread.Start()
    sta_thread.Join()
    return True
