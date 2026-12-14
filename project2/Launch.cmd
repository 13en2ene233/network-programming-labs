@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m udp_transfer gui %1
    exit /b
)
py -3.11 -c "import tkinter" >nul 2>&1
if not errorlevel 1 (
    start "" pyw -3.11 -m udp_transfer gui %1
    exit /b
)
set "PROJECT2_PYTHON=..\project5\.runtime\cpython-3.11.16-windows-x86_64-none\pythonw.exe"
if exist "%PROJECT2_PYTHON%" (
    start "" "%PROJECT2_PYTHON%" -m udp_transfer gui %1
    exit /b
)
echo Python 3.11 with Tkinter is required. See README.md.
pause
