@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -m pytest tests -v -p no:cacheprovider
if errorlevel 1 goto end
".venv\Scripts\python.exe" scripts\experiment.py
:end
pause
