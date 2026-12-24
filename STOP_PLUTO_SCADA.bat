@echo off
chcp 65001 >nul
echo Stopping PLUTO SCADA runtime gracefully...
if exist "%ProgramFiles%\PLUTO SCADA\PLUTO SCADA.exe" (
    "%ProgramFiles%\PLUTO SCADA\PLUTO SCADA.exe" --stop >nul 2>nul
)
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*run_pluto_scada.py*' -or $_.Name -eq 'PLUTO SCADA.exe' } | ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }" >nul 2>nul
echo [OK] PLUTO SCADA runtime stopped.
pause
