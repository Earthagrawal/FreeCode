"""Lifecycle of the private, loopback-only Code OSS terminal server."""

from __future__ import annotations

import atexit
from contextlib import suppress
import http.client
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import threading

from unigravity.config import APP_DIR


_process: subprocess.Popen | None = None
_connection: dict[str, int | str] | None = None


def get_connection() -> dict[str, int | str] | None:
    """For the local workbench only. Never include in status or MCP responses."""
    process = _process
    return _connection if process is not None and process.poll() is None else None


def _server_environment() -> tuple[str | None, dict[str, str]]:
    """Code OSS passes this private environment to its PTY children."""
    env = dict(os.environ, UNIGRAVITY_SERVER_STDIN="1")
    root = APP_DIR / "runtimes"
    if not (root / "bundle.json").is_file():
        return shutil.which("node"), env

    paths = ["bin", "node", "python", "python/Scripts", "mingw/bin", "rust/bin", "go/bin", "java/bin"]
    env["PATH"] = os.pathsep.join([*(str(root / name) for name in paths), env.get("PATH", "")])
    # Leave system installations intact when the optional portable tools are absent.
    if (root / "java/bin/javac.exe").is_file():
        env["JAVA_HOME"] = str(root / "java")
    if (root / "go/bin/go.exe").is_file():
        env["GOROOT"] = str(root / "go")
        env["GOTOOLCHAIN"] = "local"
    if (root / "rust/bin/rustc.exe").is_file() and (root / "mingw/bin/gcc.exe").is_file():
        env["CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER"] = str(root / "mingw/bin/gcc.exe")
    # Do not carry a build PC's activated venv into the user's terminal.
    for key in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH"):
        env.pop(key, None)
    return str(root / "node/node.exe"), env


def start() -> None:
    global _process, _connection
    entry = APP_DIR / "workbench" / ".unigravity-server" / "out" / "server-main.js"
    node, env = _server_environment()
    if not node or not entry.is_file():
        print("[Unigravity] Local terminal unavailable. Check Node and build the Code OSS server.", flush=True)
        return

    data = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Unigravity" / "CodeOSS"
    token = secrets.token_hex(32)
    listening = threading.Event()
    port = 0
    error_code = ""
    try:
        data.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=data) as private:
            key = Path(private) / "connection.key"
            key.write_text(token, encoding="ascii")
            _process = process = subprocess.Popen(
                [node, str(entry), "--host", "127.0.0.1", "--port", "0",
                 "--connection-token-file", str(key), "--server-data-dir", str(data),
                 "--disable-telemetry"],
                cwd=entry.parent, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )

            def drain() -> None:
                nonlocal port, error_code
                # Upstream can print authenticated URLs. Do not forward raw output.
                with process.stdout as output:
                    for line in output:
                        match = re.fullmatch(r"Extension host agent listening on (\d+)", line.strip())
                        if match and not port:
                            port = int(match[1])
                            listening.set()
                        elif not error_code and (code := re.search(r"\b(?:ERR_[A-Z_]+|MODULE_NOT_FOUND)\b", line)):
                            error_code = code[0]
                listening.set()

            threading.Thread(target=drain, daemon=True).start()
            if not listening.wait(12) or not port:
                raise OSError("Code OSS did not bind")
            # The bind message precedes token loading. Keep the file until startup finishes.
            probe = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            try:
                probe.request("GET", "/version")
                if probe.getresponse().status != 200:
                    raise OSError("Code OSS did not initialize")
            finally:
                probe.close()
        _connection = {"port": port, "token": token}
        if (APP_DIR / "runtimes/bundle.json").is_file() and (entry.parent / "run-file.mjs").is_file():
            _connection["appDir"] = str(APP_DIR)
            # Use the system shell, never a same-named file in the workspace.
            shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            if shell.is_file():
                _connection["powershell"] = str(shell)
    except (OSError, http.client.HTTPException) as exc:
        stop()
        print(f"[Unigravity] Code OSS terminal unavailable ({error_code or type(exc).__name__}). Editor startup continues.", flush=True)


@atexit.register
def stop() -> None:
    global _process, _connection
    process, _process, _connection = _process, None, None
    if process is None or process.poll() is not None:
        return
    try:
        process.stdin.close()  # Let Code OSS dispose its PTY host on EOF.
        process.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        if os.name == "nt" and process.poll() is None:
            with suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [str(Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"),
                     "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW, timeout=3,
                )
        if process.poll() is None:
            process.kill()
