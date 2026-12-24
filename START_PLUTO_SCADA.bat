@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    call INSTALL_PLUTO_SCADA.bat
)
start "" ".venv\Scripts\pythonw.exe" "%~dp0run_pluto_scada.py" --host 0.0.0.0 --port 8000 --open-browser
exit /b 0
