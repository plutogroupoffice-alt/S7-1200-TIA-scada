# BUILD_WINDOWS.ps1 - Build the PLUTO SCADA Windows installer locally.
#
# Run from the extracted source package (repo root) in PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\BUILD_WINDOWS.ps1
#
# Requirements (checked below):
#   - Python 3.11+   (https://www.python.org/downloads/)
#   - Node.js 18+    (https://nodejs.org/)
#   - Inno Setup 6/7 (https://jrsoftware.org/isdl.php)
# An internet connection is needed for the first run (pip / npm downloads).
#
# Outputs (installer\output\):
#   PLUTO-SCADA-Setup-<version>.exe      <- the Windows setup the plant PCs install
#   PLUTO-SCADA-Portable-<version>.zip   <- portable build, run without installing
#   PLUTO-SCADA-Source-<version>.zip, S7-1200 LineControl + PLC tag workbooks (TIA V17)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Fail($msg) { Write-Host "`n[BUILD_WINDOWS] ERROR: $msg" -ForegroundColor Red; exit 1 }

# --- Python (prefer the py launcher with 3.11, fall back to python on PATH) ---
$pythonCmd = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3.11 --version *> $null
    if ($LASTEXITCODE -eq 0) { $pythonCmd = @('py', '-3.11') }
}
if (-not $pythonCmd -and (Get-Command python -ErrorAction SilentlyContinue)) { $pythonCmd = @('python') }
if (-not $pythonCmd) { Fail 'Python 3.11+ not found. Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH") and re-run.' }
$pyVer = & $pythonCmd[0] $pythonCmd[1..($pythonCmd.Count-1)] --version 2>&1
Write-Host "[BUILD_WINDOWS] Python: $pyVer"

# --- Node.js ---
$node = Get-Command node -ErrorAction SilentlyContinue
if (-not $node) { Fail 'Node.js not found. Install LTS from https://nodejs.org/ and re-run.' }
$nodeVer = (& node --version).Trim()
$nodeMajor = [int]($nodeVer.TrimStart('v').Split('.')[0])
if ($nodeMajor -lt 18) { Fail "Node.js $nodeVer is too old (18+ required). Update from https://nodejs.org/ and re-run." }
Write-Host "[BUILD_WINDOWS] Node: $nodeVer"

# --- Inno Setup (only the compiler is needed; build_release.ps1 does the rest) ---
$iscc = @(
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 7\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { Fail 'Inno Setup compiler (ISCC.exe) not found. Install Inno Setup 6/7 from https://jrsoftware.org/isdl.php and re-run.' }
Write-Host "[BUILD_WINDOWS] Inno Setup: $iscc"

# --- Build (delegates to the verified release script) ---
Write-Host "`n[BUILD_WINDOWS] Building setup + portable + TIA packages (first run downloads dependencies and can take several minutes)..."
& .\packaging_win\build_release.ps1 -InnoCompiler $iscc
if ($LASTEXITCODE -ne 0) { Fail "packaging_win\build_release.ps1 failed with exit code $LASTEXITCODE (see errors above)." }

$version = & $pythonCmd[0] $pythonCmd[1..($pythonCmd.Count-1)] -c 'from pluto_scada import __version__; print(__version__)'
Write-Host "`n[BUILD_WINDOWS] DONE. Installer: installer\output\PLUTO-SCADA-Setup-$version.exe" -ForegroundColor Green
Write-Host "[BUILD_WINDOWS] Portable:  installer\output\PLUTO-SCADA-Portable-$version.zip"
