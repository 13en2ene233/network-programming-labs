@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m udp_transfer web --open
    if errorlevel 1 pause
    exit /b
)
py -3.11 -c "import sys" >nul 2>&1
if not errorlevel 1 (
    py -3.11 -m udp_transfer web --open
    if errorlevel 1 pause
    exit /b
)
set "PROJECT2_PYTHON=..\project5\.runtime\cpython-3.11.16-windows-x86_64-none\python.exe"
if exist "%PROJECT2_PYTHON%" (
    "%PROJECT2_PYTHON%" -m udp_transfer web --open
    if errorlevel 1 pause
    exit /b
)
echo Python 3.11 is required. See README.md.
pause
