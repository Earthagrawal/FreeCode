@echo off
setlocal
cd /d "%~dp0" || exit /b 1
powershell.exe -NoProfile -File "%~dp0packaging\build_release.ps1" %*
if errorlevel 1 (
  echo Build stopped. Check the message above.
  pause
  exit /b 1
)
echo Ready: Unigravity_Release\Unigravity.exe
