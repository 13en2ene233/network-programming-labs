@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_local.ps1" -PlatformPort 8001
if errorlevel 1 (
  echo JobLens failed to start. Check the message above.
  pause
  exit /b 1
)
start "" "http://127.0.0.1:8001/"
echo JobLens is running at http://127.0.0.1:8001/
echo Keep this window or close it; the services continue in the background.
pause
