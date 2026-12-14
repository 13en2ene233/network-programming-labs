$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonExe = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExe)) {
    Write-Host 'Create the Python 3.11 virtual environment using README.md first.'
    Read-Host 'Press Enter to close'
    exit 1
}
& $pythonExe run.py --open
if ($LASTEXITCODE -ne 0) { Read-Host 'Startup failed. Press Enter to close' }
