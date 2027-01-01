param([switch]$Zip)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
function Invoke-BuildStep([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE" }
}
if (Test-Path -LiteralPath 'Unigravity_Release') {
    throw 'Move the existing Unigravity_Release folder aside before rebuilding.'
}
if (!(Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    Invoke-BuildStep 'python' @('-m','venv','.venv')
}
$Python = (Resolve-Path '.venv\Scripts\python.exe').Path
Invoke-BuildStep $Python @('-m','pip','install','-r','requirements.txt','pyinstaller==6.22.3')
Invoke-BuildStep $Python @('packaging/restore_editor.py')
Invoke-BuildStep 'go' @('-C','tunnel','build','-trimpath','-buildvcs=false','-ldflags=-s -w','-o','../unigravity-tunnel.exe','.')
Invoke-BuildStep $Python @('-m','PyInstaller','--noconfirm','--clean','packaging/Unigravity.spec')
$ReleaseArgs = @('packaging/assemble_release.py')
if ($Zip) { $ReleaseArgs += '--zip' }
Invoke-BuildStep $Python $ReleaseArgs
