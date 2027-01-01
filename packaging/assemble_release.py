"""Assemble the portable Windows folder and a ZIP64 archive from built assets."""
import json
from pathlib import Path
import shutil
import tempfile
import zipfile

from prepare_runtimes import prepare

ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / "workbench"
SERVER = CODE / ".unigravity-server"


def package_path(parent, name):
    # pnpm exposes each package's dependencies beside its resolved real directory.
    for folder in (parent, *parent.parents):
        if folder.name != "node_modules":
            candidate = folder / "node_modules" / name
            if (candidate / "package.json").is_file():
                return candidate.resolve()
        if folder == CODE:
            break
    return None


def copy_server(destination):
    shutil.copytree(SERVER, destination, ignore=shutil.ignore_patterns("node_modules"))
    modules = destination / "node_modules"
    installed = {}

    def install(name, parent, target, optional=False):
        source = package_path(parent, name)
        if not source:
            if optional:
                return
            raise FileNotFoundError(f"Missing Code OSS dependency {name} required by {parent.name}")
        # Hoist the first version, nesting only packages with conflicting versions.
        folder = modules / name
        if folder in installed and installed[folder] != source:
            folder = target / "node_modules" / name
        if folder in installed:
            return
        installed[folder] = source
        def skip(path, names):
            if name in {"@parcel/watcher", "@vscode/windows-process-tree"}:
                if Path(path) == source / "build":
                    return set(names) - {"Release"}
                if Path(path) == source / "build/Release":
                    return {n for n in names if not n.endswith(".node")}
            if (name, Path(path).name) in {("@vscode/ripgrep-universal", "bin"), ("node-pty", "prebuilds")}:
                return set(names) - {"win32-x64"}
            return shutil.ignore_patterns("node_modules", ".git", "*.pdb", "*.js.map")(path, names)

        shutil.copytree(source, folder, ignore=skip)
        info = json.loads((source / "package.json").read_text(encoding="utf-8-sig"))
        optional_deps = info.get("optionalDependencies", {})
        for child in info.get("dependencies", {}):
            if child not in optional_deps:
                install(child, source, folder)
        for child in optional_deps:
            # The terminal server imports the SDK, but does not launch its optional AI CLI.
            if not child.startswith("@microsoft/copilot-sdk-"):
                install(child, source, folder, optional=True)

    for name in json.loads((SERVER / "external-packages.json").read_text()):
        install(name, CODE, destination)
    # The standalone Run Code helper is copied as-is, outside esbuild's server graph.
    install("tsx", CODE / "extensions/copilot", destination)


def portable_python(python):
    # pip creates Windows launchers with absolute build-machine paths.
    # Keep their original entry points but invoke the adjacent interpreter.
    for exe in (python / "Scripts").glob("*.exe"):
        if not zipfile.is_zipfile(exe):
            continue
        with zipfile.ZipFile(exe) as archive:
            entry = archive.read("__main__.py")
        exe.with_name(exe.stem + "-script.py").write_bytes(entry)
        exe.with_suffix(".cmd").write_text(
            '@"%~dp0..\\python.exe" "%~dp0' + exe.stem + '-script.py" %*\n', encoding="ascii")
        exe.unlink()
    for compiled in python.rglob("*.pyc"):
        if compiled.parent.name == "__pycache__" and (compiled.parent.parent / (compiled.name.split(".cpython-")[0] + ".py")).is_file():
            compiled.unlink()
    for cache in python.rglob("__pycache__"):
        if not any(cache.iterdir()):
            cache.rmdir()


def finish_portable(stage):
    # This runs only on a clean staging tree, never on a developer's existing tools.
    runtimes = stage / "runtimes"
    portable_python(runtimes / "python")
    for symbols in (runtimes / "python").rglob("*.pdb"):
        symbols.unlink()
    for item in ("@parcel/watcher/build/Release/watcher.node", "@vscode/windows-process-tree/build/Release/windows_process_tree.node"):
        if not (stage / "workbench" / SERVER.name / "node_modules" / item).is_file():
            raise FileNotFoundError(item)
    native = ROOT / "native-build/VSCode-win32-x64"
    if not (native / "Unigravity.exe").is_file():
        raise FileNotFoundError("Build the native Code OSS desktop first.")
    native.rename(stage / "editor")
    shutil.copy2(ROOT / "packaging/Start Unigravity.bat", stage)
    required = ["Unigravity.exe", "unigravity-tunnel.exe", "runtimes/node/node.exe",
                "runtimes/python/python.exe", "runtimes/go/bin/go.exe", "runtimes/mingw/bin/g++.exe",
                "runtimes/typescript/bin/tsc", "workbench/.unigravity-server/out/server-main.js",
                "workbench/.unigravity-server/node_modules/tsx/dist/loader.mjs"]
    for file in required:
        if not (stage / file).is_file():
            raise FileNotFoundError(file)


def assemble(*, zip_release=False):
    output = ROOT / "Unigravity_Release"
    archive = ROOT / "Unigravity_Windows.zip"
    if output.exists():
        raise SystemExit(f"Move the previous release first to preserve its local data: {output}")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".toolchains-") as tmp:
        stage = Path(tmp) / "release"
        stage.mkdir()
        for file in ("dist/Unigravity.exe", "unigravity-tunnel.exe", "packaging/START_HERE.txt"):
            shutil.copy2(ROOT / file, stage)
        print("Copying the Code OSS server and its runtime packages...", flush=True)
        copy_server(stage / "workbench" / SERVER.name)
        # Avoid shipping user-installed packages or credentials from the development runtime.
        prepare(stage / "runtimes")
        finish_portable(stage)
        if not zip_release:
            stage.rename(output)
            print(f"Built {output}")
            return
        if archive.exists():
            raise FileExistsError(archive)
        print("Compressing Windows ZIP64 release...", flush=True)
        temporary_zip = Path(tmp) / archive.name
        with zipfile.ZipFile(temporary_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=9, allowZip64=True) as z:
            for file in stage.rglob("*"):
                if file.is_file() or (file.is_dir() and not any(file.iterdir())):
                    z.write(file, file.relative_to(stage))
        stage.rename(output)
        temporary_zip.replace(archive)
    print(f"Built {output} and {archive}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--zip", action="store_true")
    assemble(zip_release=parser.parse_args().zip)
