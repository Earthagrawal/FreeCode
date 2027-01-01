"""Thin root launcher entrypoint for Unigravity (dev & PyInstaller .exe)."""

import os
import sys

# A windowed executable has no console streams for Uvicorn's formatters.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

from unigravity.shell.launcher import main, run_workbench

if __name__ == "__main__":
    if sys.argv[1:2] == ["--workbench"]:
        raise SystemExit(run_workbench(empty="--empty" in sys.argv[2:]))
    main()
