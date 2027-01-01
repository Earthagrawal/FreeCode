"""
True Dual-WebView2 Native Desktop Host for Unigravity (Windows).
Hosts TWO real Microsoft Edge WebView2 controls inside ONE native WinForms window:
  1. ide_view     (Dock=Fill)  -> http://127.0.0.1:8766/ui (Explorer, Editor, Bottom Panel, Right Header)
  2. browser_view (Child Rect) -> Live Gemini / ChatGPT / Any URL strictly clipped inside #webDockHost
Zero floating windows, zero X-Frame-Options blocks, persistent Google Login cookies.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
from pathlib import Path
from typing import Callable

from unigravity.config import APP_DIR, UI_DIR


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
        self._navigation_id: int | None = None
        self.replacing_url = False
        self._capture_timer = None
        self._finish_capture = None
        self._after_capture = None
        self._visible = False
        self._bounds = (0, 0, 0, 0)  # (vx, vy, w, h)
        self._alive = True
        self._on_url_change: Callable[[str, str], None] | None = None
        self.on_new_tab: Callable[[str], None] | None = None

    def new_window_requested(self, _sender, args) -> None:
        # Suppress WebView2's standalone window even if the panel rejects the URL.
        args.Handled = True
        if self.on_new_tab and self._on_url_change:
            self.on_new_tab(str(args.Uri))

    def capture_chat(self, url, callback) -> None:
        """Sample changed messages on the UI thread without blocking WebView2."""
        def configure():
            from System import Action
            from System.Windows.Forms import Timer
            if self._finish_capture:
                self._finish_capture()
            if not callback:
                return
            try:
                script = (UI_DIR / "chat-capture.js").read_text(encoding="utf-8")
            except OSError:
                return
            timer = Timer()
            busy = False
            saved = None

            def sample(final=False):
                nonlocal busy
                if busy and not final:
                    return
                core = self.browser_view.CoreWebView2
                if not core or str(core.Source) != url or self._pending_url or self._navigation_id is not None:
                    if final:
                        resume()
                    return
                task = core.ExecuteScriptAsync(f"({script})({json.dumps(url)}, {json.dumps(final)})")

                def completed():
                    nonlocal busy, saved
                    busy = False
                    try:
                        if final and self._after_capture is not queued:
                            return
                        if not final and timer is not self._capture_timer:
                            return
                        result = str(task.Result)
                        if result != "null" and result != saved:
                            callback(json.loads(result), final=final)
                            saved = result
                    except Exception:
                        pass
                    finally:
                        if final:
                            resume()

                task.GetAwaiter().OnCompleted(Action(completed))
                busy = True

            def resume():
                if self._after_capture is queued:
                    self._after_capture = None
                    timer.Dispose()
                    for action in queued:
                        action()

            queued = []

            def finish():
                self._finish_capture = None
                self._capture_timer = None
                timer.Stop()
                # Give the outgoing document one last read before reusing the WebView.
                self._after_capture = queued
                try:
                    timer.Interval = 750
                    timer.Start()
                    sample(True)
                except Exception:
                    resume()

            def tick(_sender, _args):
                if timer is not self._capture_timer:
                    resume()
                    return
                try:
                    sample()
                except Exception:
                    pass

            self._finish_capture = finish
            self._capture_timer = timer
            timer.Interval = 5000
            timer.Tick += tick
            timer.Start()

        self._invoke(lambda: self._after_chat(configure))

    def _after_chat(self, action):
        if self._after_capture is None:
            action()
        else:
            self._after_capture.append(action)

    def navigation_started(self, args) -> None:
        requested = bool(self._pending_url)
        if self._pending_url:
            # A previous Navigate can still be queued on the WebView thread.
            if str(args.Uri).rstrip("/") != self._pending_url.rstrip("/"):
                return
            self._pending_url = None
        if args.NavigationId != self._navigation_id:
            self.replacing_url = requested
        self._navigation_id = args.NavigationId

    def navigation_completed(self, args) -> None:
        if args.NavigationId != self._navigation_id:
            return
        self._navigation_id = None
        if args.IsSuccess:
            self.notify_source_changed()
        self.replacing_url = False

    def notify_source_changed(self) -> None:
        if self._pending_url or self._navigation_id is not None or not self._on_url_change:
            return
        try:
            url = str(self.browser_view.CoreWebView2.Source or "").strip()
            title = str(self.browser_view.CoreWebView2.DocumentTitle or "").strip()
            if url.startswith(("http://", "https://")):
                self._on_url_change(url, title)
        except Exception:
            pass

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
        if self._pending_url and self._on_url_change:
            self.navigate(self._pending_url, self._on_url_change)
        if self._visible and self._bounds[2] > 60 and self._bounds[3] > 60:
            self.set_bounds(*self._bounds)
            self.set_visible(True)

    def is_running(self) -> bool:
        return self._alive and not self.form.IsDisposed

    def navigate(self, url: str, on_change: Callable[[str, str], None]) -> None:
        def _do() -> None:
            self._on_url_change = on_change
            self._navigation_id = None
            self._pending_url = url
            if not self._ready or self.browser_view.CoreWebView2 is None:
                return
            try:
                self.browser_view.CoreWebView2.Stop()
                self.browser_view.CoreWebView2.Navigate(url)
                if self._visible:
                    self.browser_view.Visible = True
                    self.browser_view.BringToFront()
            except Exception:
                pass

        self._invoke(lambda: self._after_chat(_do))

    def reload(self) -> None:
        self._invoke(lambda: self.browser_view.CoreWebView2.Reload())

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
            self._pending_url = None
            self._on_url_change = None
            self._navigation_id = None
            self.browser_view.Visible = False
            try:
                if self._ready and self.browser_view.CoreWebView2 is not None:
                    self.browser_view.CoreWebView2.Navigate("about:blank")
            except Exception:
                pass

        self._invoke(lambda: self._after_chat(_do))

    def focus_window(self) -> None:
        def _do() -> None:
            from System.Windows.Forms import FormWindowState
            if self.form.WindowState == FormWindowState.Minimized:
                self.form.WindowState = FormWindowState.Normal
            self.form.Show()
            self.form.Activate()

        self._invoke(_do)

    def close_window(self) -> None:
        # FormClosing can be cancelled. Only FormClosed marks the bridge dead.
        self._invoke(self.form.Close)


def run_dual_webview_window(
    ide_url: str,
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
        from System import Action  # type: ignore
        from System.Drawing import Color, Point, Size  # type: ignore
        from System.Threading import ApartmentState, Thread as NetThread, ThreadStart  # type: ignore
        from System.Windows.Forms import (  # type: ignore
            Application,
            DockStyle,
            Form,
            FormWindowState,
        )
    except Exception as exc:
        print(f"[Unigravity] Native WebView2 unavailable ({exc}); falling back to browser app mode.", flush=True)
        return False

    def _sta_main() -> None:
        Application.EnableVisualStyles()

        form = Form()
        form.Text = "Unigravity IDE — Local AI Bridge"
        form.BackColor = Color.FromArgb(20, 20, 22)
        form.Size = Size(1440, 900)
        form.WindowState = FormWindowState.Maximized
        try:
            from System.Drawing import Icon  # type: ignore
            from unigravity.config import ICON_ICO_FILE
            if ICON_ICO_FILE.exists():
                form.Icon = Icon(str(ICON_ICO_FILE))
        except Exception:
            pass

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

        close_approved = False

        def _on_closing(_sender, args) -> None:
            core = ide_view.CoreWebView2
            if close_approved or core is None or str(core.Source) != ide_url:
                return
            # WebView2 disposal cannot wait for an async beforeunload handler.
            args.Cancel = True
            bridge.focus_window()  # Save As may need input after a tray quit.
            core.ExecuteScriptAsync("""
                if (window.saveThenQuit) window.saveThenQuit();
                else if (!window.workbench?.()?.hasDirty()) chrome.webview.postMessage('unigravity:saved');
            """)

        def _on_ide_message(_sender, args) -> None:
            nonlocal close_approved
            if str(args.Source) != ide_url:
                return
            if str(args.WebMessageAsJson) == '"unigravity:runtimes"':
                folder = APP_DIR / "runtimes"
                if folder.is_dir():
                    os.startfile(folder, "explore")
                return
            if str(args.WebMessageAsJson) != '"unigravity:saved"':
                return
            close_approved = True
            if bridge._finish_capture:
                bridge._finish_capture()
            bridge._after_chat(lambda: form.BeginInvoke(Action(form.Close)))

        def _on_ide_context_menu(_sender, args) -> None:
            # Code OSS owns its iframe's menus. Leave the dashboard's native menus alone.
            frame = str(args.ContextMenuTarget.FrameUri or "")
            if frame.startswith(f"{ide_url.rstrip('/')}/workbench/"):
                args.Handled = True

        def _on_ide_init(_sender, _args) -> None:
            try:
                core = ide_view.CoreWebView2
                core.WebMessageReceived += _on_ide_message
                try:
                    core.ContextMenuRequested += _on_ide_context_menu
                except Exception:
                    pass  # Older WebView2 runtimes only support DOM cancellation.
                core.Navigate(ide_url)
            except Exception:
                pass

        def _on_browser_init(_sender, _args) -> None:
            try:
                core = browser_view.CoreWebView2
                core.NewWindowRequested += bridge.new_window_requested
                core.Settings.AreDefaultContextMenusEnabled = True
                core.NavigationStarting += lambda _s, args: bridge.navigation_started(args)
                core.SourceChanged += lambda _s, _a: bridge.notify_source_changed()
                core.NavigationCompleted += lambda _s, args: bridge.navigation_completed(args)
                core.DocumentTitleChanged += lambda _s, _a: bridge.notify_source_changed()
                bridge.mark_ready()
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
            if bridge._capture_timer is not None:
                bridge._capture_timer.Dispose()
            bridge._alive = False
            on_window_closed()

        form.Shown += _on_shown
        form.FormClosing += _on_closing
        form.FormClosed += _on_closed
        Application.Run(form)

    sta_thread = NetThread(ThreadStart(_sta_main))
    sta_thread.SetApartmentState(ApartmentState.STA)
    sta_thread.Start()
    sta_thread.Join()
    return True
