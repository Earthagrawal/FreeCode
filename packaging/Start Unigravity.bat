@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if /i "%~1"=="--desktop" goto desktop
if /i "%~1"=="--workbench" goto standalone
if /i "%~1"=="--empty" goto empty
choice /c 12Q /n /m "[1] Desktop + tunnel   [2] Standalone Editor   [Q] Quit  "
if errorlevel 3 exit /b 0
if errorlevel 2 goto standalone
if not errorlevel 1 exit /b 1
:desktop
start "" "%~dp0Unigravity.exe"
exit /b %errorlevel%
:standalone
if /i "%~2"=="--empty" goto empty
start "" "%~dp0Unigravity.exe" --workbench
exit /b %errorlevel%
:empty
start "" "%~dp0Unigravity.exe" --workbench --empty
