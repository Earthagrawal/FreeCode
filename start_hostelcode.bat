@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" hostelcode_app.py
) else (
    python hostelcode_app.py
)
