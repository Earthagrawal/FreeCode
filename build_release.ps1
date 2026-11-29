# Build a standalone, zero-dependency HostelCode_Release folder + ZIP for Windows
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$PyExe = if (Test-Path ".\.venv\Scripts\python.exe") { ".\.venv\Scripts\python.exe" } else { "python" }

Write-Host "==> 1/4 Installing packaging dependencies (fastapi, uvicorn, pystray, pillow, pyinstaller)..." -ForegroundColor Cyan
& $PyExe -m pip install -q -r requirements.txt pyinstaller
if ($LASTEXITCODE -ne 0) { throw "pip install failed." }

Write-Host "==> 2/4 Compiling standalone HostelCode.exe (no Python needed on target PC)..." -ForegroundColor Cyan
& $PyExe -m PyInstaller `
  --noconfirm `
  --clean `
  --onefile `
  --noconsole `
  --name HostelCode `
  --add-data "ui;ui" `
  --hidden-import "uvicorn.logging" `
  --hidden-import "uvicorn.loops" `
  --hidden-import "uvicorn.loops.auto" `
  --hidden-import "uvicorn.protocols" `
  --hidden-import "uvicorn.protocols.http" `
  --hidden-import "uvicorn.protocols.http.auto" `
  --hidden-import "uvicorn.protocols.websockets" `
  --hidden-import "uvicorn.protocols.websockets.auto" `
  --hidden-import "uvicorn.lifespan" `
  --hidden-import "uvicorn.lifespan.on" `
  --hidden-import "pystray._win32" `
  hostelcode_app.py

Write-Host "==> 3/4 Assembling clean HostelCode_Release folder (excluding your private tsnet-state & db)..." -ForegroundColor Cyan
$OutDir = ".\HostelCode_Release"
if (Test-Path $OutDir) { Remove-Item -Recurse -Force $OutDir }
New-Item -ItemType Directory -Path $OutDir | Out-Null

Copy-Item ".\dist\HostelCode.exe" "$OutDir\HostelCode.exe"
Copy-Item ".\unigravity-tunnel.exe" "$OutDir\unigravity-tunnel.exe"
Copy-Item ".\START_HERE.txt" "$OutDir\START_HERE.txt"

Write-Host "==> 4/4 Creating HostelCode_Windows.zip..." -ForegroundColor Cyan
$ZipPath = ".\HostelCode_Windows.zip"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
Compress-Archive -Path "$OutDir\*" -DestinationPath $ZipPath

Write-Host ""
Write-Host "DONE! Send 'HostelCode_Windows.zip' (or 'HostelCode_Release' folder) to your senior." -ForegroundColor Green
Write-Host "They just unzip and double-click HostelCode.exe — no Python, no .venv, no Tailscale install needed." -ForegroundColor Green
