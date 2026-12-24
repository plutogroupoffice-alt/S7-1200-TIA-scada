param([string]$InnoCompiler = $env:ISCC)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
Set-Location (Split-Path $PSScriptRoot -Parent)

function Invoke-Checked([scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "Build step failed ($LASTEXITCODE): $Command" }
}

if (-not $InnoCompiler) {
    $InnoCompiler = @(
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 7\ISCC.exe"
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $InnoCompiler -or -not (Test-Path $InnoCompiler)) { throw 'Install Inno Setup and pass -InnoCompiler if not in its default location.' }
$npmCmd = if (Get-Command npm.cmd -ErrorAction SilentlyContinue) { 'npm.cmd' } else { 'npm' }
$pythonCmd = if (Test-Path '.venv\Scripts\python.exe') { (Resolve-Path '.venv\Scripts\python.exe').Path } else { 'python' }
$version = & $pythonCmd -c 'from pluto_scada import __version__; print(__version__)'
if ($LASTEXITCODE -ne 0 -or $version -notmatch '^\d+\.\d+\.\d+$') { throw 'Cannot resolve the release version' }
if ((Get-ChildItem pluto_scada/db/seed -Filter '*.db' -ErrorAction SilentlyContinue).Count) { throw 'Do not build with factory/demo data in the tree' }
Invoke-Checked { & $pythonCmd -m pip install -r requirements.txt pyinstaller pillow pystray }
Push-Location frontend
try {
    Invoke-Checked { & $npmCmd ci --no-audit --no-fund }
    Invoke-Checked { & $npmCmd run build }
} finally { Pop-Location }
Invoke-Checked { & $pythonCmd tools/make_app_icon.py }
Invoke-Checked { & $pythonCmd -m PyInstaller --noconfirm --clean packaging_win/pluto_scada.spec }
Invoke-Checked { & $pythonCmd -m tools.package_release }

$output = Join-Path $PWD 'installer\output'
$application = Join-Path $PWD 'dist\PLUTO SCADA'
$files = New-Item -ItemType Directory -Force -Path (Join-Path $application 'TIA_V17_Sources')
Copy-Item (Join-Path $output "S7-1200_LineControl_V17_$version.zip") $files.FullName
Copy-Item (Join-Path $output "S7-1200-TIA-PLC-Tags-$version.xlsx") $files.FullName
Copy-Item (Join-Path $output "S7-1200-TIA-Tag-Catalog-$version.xlsx") $files.FullName
Copy-Item -LiteralPath @(
    'docs/TIA_V17_RECEIVING_AR.md',
    'docs/F1_UPPER_TANK_SETTINGS_AR.md',
    'docs/F1_PROGRAM_INTERLOCK_AR.md',
    'docs/F1_STABILITY_PHASE1_AR.md',
    'docs/F1_IO_MAINTENANCE_PHASE2_AR.md'
) -Destination $files.FullName
$portable = Join-Path $output "PLUTO-SCADA-Portable-$version.zip"
Invoke-Checked { & $pythonCmd -c 'import shutil,sys; shutil.make_archive(sys.argv[1][:-4], "zip", "dist", "PLUTO SCADA")' $portable }

$innoArgs = @('/Qp', "/DAppVersion=$version")
if (Test-Path (Join-Path (Split-Path $InnoCompiler -Parent) 'Languages\Arabic.isl')) { $innoArgs += '/DWithArabic' }
Invoke-Checked { & $InnoCompiler @innoArgs 'packaging_win\pluto_scada_installer.iss' }
if (-not (Test-Path (Join-Path $output "PLUTO-SCADA-Setup-$version.exe"))) { throw 'The versioned Windows setup was not produced' }
Get-ChildItem -Path $output -File | Format-Table Name, Length
