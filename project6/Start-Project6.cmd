@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m scripts.run --open %*
    goto done
)
py -3.11 -c "import fastapi,uvicorn,cryptography" >nul 2>&1
if not errorlevel 1 (
    py -3.11 -m scripts.run --open %*
    goto done
)
echo Install Python 3.11 and dependencies in requirements.txt. See README.md.
pause
exit /b 1
:done
if errorlevel 1 pause
