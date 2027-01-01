"""Stage portable Node.js, Python, TypeScript, MinGW and Go on the Windows x64 build PC."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.request import Request, urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "runtimes"
CACHE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Unigravity" / "downloads"
TS = ROOT / "workbench" / "extensions" / "node_modules" / "typescript"


COMPILERS = {
    "mingw": [
        "https://github.com/brechtsanders/winlibs_mingw/releases/download/16.2.0posix-23.1.3-14.0.0-ucrt-r3/winlibs-x86_64-posix-seh-gcc-16.2.0-mingw-w64ucrt-14.0.0-r3.zip",
        "3c69305081e4a647144339a936244fcf7d3d9e558319e1ad7be2cd2886d4b6a1"
    ],
    "go": [
        "https://go.dev/dl/go1.27.5.windows-amd64.zip",
        "d32fac0b088b92c35df5c230fd5e8a71f3b68c5196c5c53dd349cbcb989e1847"
    ]
}
COMPILER_BINS = {"mingw": ("gcc.exe", "g++.exe"), "go": ("go.exe",)}


def request(url, *, timeout=90, **headers):
    if not url.startswith("https://"):
        raise ValueError(f"Expected HTTPS URL: {url}")
    return urlopen(Request(url, headers={"User-Agent": "Unigravity-bundle/1", **headers}), timeout=timeout)


def bundle_sources():
    CACHE.mkdir(parents=True, exist_ok=True)
    return {
        "node": [
            "https://nodejs.org/dist/v24.24.0/node-v24.24.0-win-x64.zip",
            "97cde0e6f2bfc44422cdb37ea507ca06f257b8bd70852ee532d44684e46561fc"
        ],
        "python": [
            "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-x86_64-pc-windows-msvc-install_only.tar.gz",
            "b5bd28026facbca690b9bd546d98e638a1fa9351298de0896f0d31073c4e7a81"
        ]
    } | COMPILERS


def download(name, url, digest):
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError(f"Invalid checksum for {name}")
    final = CACHE / digest
    partial = final.with_suffix(".part")
    print(f"{name}: {url.rsplit('/', 1)[-1]}", flush=True)
    if final.is_file():
        with final.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == digest:
                return final
    for attempt in range(3):
        offset = partial.stat().st_size if partial.exists() else 0
        try:
            headers = {"Range": f"bytes={offset}-"} if offset else {}
            with request(url, timeout=30, **headers) as source:
                if source.status != 206:
                    offset = 0
                size = offset + int(source.headers.get("Content-Length", 0))
                total = f"{size / 1048576:.2f}" if size > offset else "?"
                with partial.open("ab" if offset else "wb") as dest:
                    next_update = 0
                    while chunk := source.read1(64 * 1024):
                        dest.write(chunk)
                        now = time.monotonic()
                        if now >= next_update or dest.tell() == size:
                            print(f"\r  {dest.tell() / 1048576:.2f} / {total} MiB", end="", flush=True)
                            next_update = now + 0.5
                    if size > offset and dest.tell() < size:
                        raise OSError("Download interrupted")
            print()
            with partial.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                    partial.unlink()
                    raise ValueError(f"SHA-256 mismatch for {name}. Extraction cancelled.")
            partial.replace(final)
            return final
        except OSError as exc:
            if getattr(exc, "code", None) == 416:
                partial.unlink(missing_ok=True)
            if attempt == 2:
                raise
            print(f"\n  {name}: {exc}. Retrying in 2 seconds (attempt {attempt + 2}/3)...", flush=True)
            time.sleep(2)
    raise RuntimeError(name)


def extract(archive, folder, name, stage):
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            z.extractall(folder)
    else:
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")
    roots = [d for d in folder.iterdir() if d.is_dir()]
    if len(roots) != 1:
        raise ValueError(f"Unexpected {name} archive layout: {roots}")
    roots[0].rename(stage / name)


def ensure_compilers(destination):
    missing = {}
    for name, binaries in COMPILER_BINS.items():
        folder = destination / name
        if not folder.exists():
            missing[name] = COMPILERS[name]
        elif not all((folder / "bin" / exe).is_file() for exe in binaries):
            raise ValueError(f"Incomplete {name} installation. Check {folder} before retrying.")
    if not missing:
        return
    manifest = destination / "bundle.json"
    data = json.loads(manifest.read_text())
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        stage = Path(tmp)
        for name, (url, digest) in missing.items():
            with tempfile.TemporaryDirectory(dir=stage) as temp:
                extract(download(name, url, digest), Path(temp), name, stage)
            if not all((stage / name / "bin" / exe).is_file() for exe in COMPILER_BINS[name]):
                raise ValueError(f"Incomplete {name} archive")
        data.setdefault("archives", {}).update(missing)
        updated = stage / "bundle.json"
        updated.write_text(json.dumps(data, indent=2))
        for name in missing:
            (stage / name).rename(destination / name)
        updated.replace(manifest)


def prepare(destination=DEST):
    if os.name != "nt" or sys.version_info < (3, 11) or not hasattr(tarfile, "data_filter"):
        raise SystemExit("Use a patched Python 3.11 or newer with tarfile.data_filter on Windows x64.")
    if destination.exists():
        if not (destination / "bundle.json").is_file():
            raise SystemExit("Existing runtimes folder has no bundle manifest. Leaving it untouched.")
        ensure_compilers(destination)
        print("Reusing the existing runtimes bundle. Installed tools and packages are unchanged.")
        return
    if not (TS / "bin/tsc").is_file():
        raise SystemExit("Missing workbench/extensions/node_modules/typescript. Install workbench dependencies first.")
    files = bundle_sources()
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".toolchains-") as tmp:
        stage = Path(tmp) / "runtimes"
        stage.mkdir()
        for name, (url, digest) in files.items():
            archive = download(name, url, digest)
            with tempfile.TemporaryDirectory(dir=tmp) as temp:
                extract(archive, Path(temp), name, stage)
        shutil.copytree(TS, stage / "typescript", ignore=shutil.ignore_patterns("node_modules"))
        # Some portable distributions only include pip in ensurepip's offline wheel.
        site = stage / "python/Lib/site-packages"
        if not (site / "pip").is_dir():
            wheel = next((stage / "python/Lib/ensurepip/_bundled").glob("pip-*.whl"), None)
            if wheel:
                with zipfile.ZipFile(wheel) as pip:
                    pip.extractall(site)
        # Relative wrappers continue to work when the release folder moves.
        commands = stage / "bin"
        commands.mkdir()
        for cmd, line in {
            "pip": r'"%~dp0..\python\python.exe" -m pip',
            "pip3": r'"%~dp0..\python\python.exe" -m pip',
            "tsc": r'"%~dp0..\node\node.exe" "%~dp0..\typescript\bin\tsc"',
            "npm": r'"%~dp0..\node\node.exe" "%~dp0..\node\node_modules\npm\bin\npm-cli.js"',
            "npx": r'"%~dp0..\node\node.exe" "%~dp0..\node\node_modules\npm\bin\npx-cli.js"',
        }.items():
            (commands / (cmd + ".cmd")).write_text("@" + line + " %*\n", encoding="ascii")
        for file in ("python/python.exe", "python/Lib/venv", "python/Lib/ensurepip",
                     "python/Lib/site-packages/pip", "node/node.exe", "node/node_modules/npm/bin/npm-cli.js",
                     "node/node_modules/npm/bin/npx-cli.js", "typescript/bin/tsc"):
            if not (stage / file).exists():
                raise ValueError(f"Incomplete bundle: missing {file}")
        ensure_compilers(stage)
        python = str(stage / "python/python.exe")
        subprocess.run([python, "-I", "-B", "-m", "pip", "install", "--no-compile",
                        "--no-warn-script-location", "--only-binary=:all:", "ipykernel==7.4.0"], check=True)
        subprocess.run([python, "-I", "-B", "-c", "import pip, venv, ipykernel"], check=True)
        ts_version = json.loads((TS / "package.json").read_text(encoding="utf-8"))["version"]
        (stage / "bundle.json").write_text(json.dumps({"archives": files, "typescript": ts_version}, indent=2))
        stage.rename(destination)
    print(f"Windows x64 runtimes ready in {destination}")


if __name__ == "__main__":
    prepare()
