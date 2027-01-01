"""Restore pinned upstream sources, then apply the editable Unigravity files."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import zipfile

from prepare_runtimes import ROOT, CACHE, download

REV = "19d8695c7850ce9de247e151530a3effdb22649f"
DIGEST = "914c5e13bc8f5c7eaf6e39918191b6adb153c2562c9c616b6c9b7e8f8b160c30"


def restore(parent=ROOT):
    dest = parent / "workbench"
    if not dest.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        archive = download("Code OSS", f"https://codeload.github.com/microsoft/vscode/zip/{REV}", DIGEST)
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            with zipfile.ZipFile(archive) as z:
                z.extractall(tmp)
            checkout = Path(tmp) / f"vscode-{REV}"
            (checkout / ".unigravity-revision").write_text(REV)
            checkout.rename(dest)
    stamp = dest / ".unigravity-revision"
    if not stamp.exists() or stamp.read_text() != REV:
        raise SystemExit("Unexpected workbench folder. Move it aside to preserve your work.")
    shutil.copytree(ROOT / "editor-src", dest, dirs_exist_ok=True)
    return dest


if __name__ == "__main__":
    code = restore()
    def run(*args, cwd=code):
        subprocess.run(args, cwd=cwd, check=True)

    # This server targets Node, so skip upstream Electron install hooks.
    run("pnpm.cmd", "install", "--frozen-lockfile", "--ignore-scripts")
    modules = code / "node_modules"
    shutil.copy2(modules / "@vscode/codicons/dist/codicon.ttf",
                 code / "src/vs/base/browser/ui/codicons/codicon/codicon.ttf")
    for name in ("@parcel/watcher", "@vscode/windows-process-tree"):
        run("npx.cmd", "--yes", "node-gyp@11.5.0", "rebuild", cwd=(modules / name).resolve())
    run("npm.cmd", "ci", "--no-audit", "--no-fund", cwd=ROOT / "memory")
    run("npm.cmd", "run", "build", cwd=ROOT / "memory")
    run("node", "web/build.mjs", cwd=ROOT)

    # Electron and the local terminal server use different native ABIs.
    native = ROOT / "native-build"
    native.mkdir(exist_ok=True)
    if (native / "VSCode-win32-x64").exists():
        raise SystemExit("Move native-build/VSCode-win32-x64 aside before rebuilding.")
    desktop = restore(native)
    # Keep vendor signatures and omit the optional machine-generated startup cache.
    gulp = desktop / "build/gulpfile.vscode.ts"
    script = gulp.read_text(encoding="utf-8")
    for task in ("patchWin32DependenciesTask(destinationFolderName)", "generateNodeCompileCacheTask(platform, destinationFolderName)"):
        line = f"packageTasks.push({task});"
        script = script.replace(line, "// Unigravity skips " + task)
    gulp.write_text(script, encoding="utf-8")
    if not (desktop / ".git").exists():
        run("git", "init", "--quiet", cwd=desktop)
    os.environ["ForceImportBeforeCppTargets"] = str(ROOT / "packaging/short-objects.targets")
    os.environ["PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"] = "1"
    run("pnpm.cmd", "install", "--frozen-lockfile", cwd=desktop)
    os.environ["VSCODE_QUALITY"] = "stable"
    os.environ["BUILD_SOURCEVERSION"] = REV
    run("pnpm.cmd", "run", "gulp", "vscode-win32-x64-min", cwd=desktop)
