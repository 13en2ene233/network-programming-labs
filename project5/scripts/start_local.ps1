param([int]$PlatformPort=8001)
$SourcePort=9000
$ErrorActionPreference='Stop'
$taskRoot=Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'service_helpers.ps1')
$taskPython=Join-Path $taskRoot '.venv311\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { $taskPython=Join-Path $taskRoot '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Create .venv and install requirements.txt first.' }
foreach ($taskPort in @($PlatformPort)) {
    if (Get-NetTCPConnection -LocalPort $taskPort -State Listen -ErrorAction SilentlyContinue) {
        throw "Port $taskPort is occupied. Stop the previous service before starting."
    }
}
$taskLogs=Join-Path $taskRoot 'logs'
New-Item -ItemType Directory -Path $taskLogs -Force | Out-Null
$taskStamp=Get-Date -Format 'yyyyMMdd-HHmmss'
$taskEntries=@()
try {
    foreach ($taskSpec in @(@{Name='backend';Module='backend.main:app';Port=$PlatformPort})) {
        $taskProc=Start-Process -FilePath $taskPython -ArgumentList '-m','uvicorn',$taskSpec.Module,'--host','127.0.0.1','--port',$taskSpec.Port -WorkingDirectory $taskRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $taskLogs "$($taskSpec.Name)-$taskStamp.stdout.log") -RedirectStandardError (Join-Path $taskLogs "$($taskSpec.Name)-$taskStamp.stderr.log")
        $taskEntries+=@{Pid=$taskProc.Id;Module=$taskSpec.Module;Port=$taskSpec.Port;Created=$taskProc.StartTime.ToUniversalTime().ToString('o')}
    }
    foreach ($taskEntry in $taskEntries) {
        $taskReady=$false
        for ($taskTry=0;$taskTry -lt 40;$taskTry++) {
            try {
                Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$($taskEntry.Port)/" -TimeoutSec 1 | Out-Null
                $taskStarted = Get-Process -Id $taskEntry.Pid -ErrorAction SilentlyContinue
                if (-not $taskStarted) { throw 'Started process exited; port may belong to another service.' }
                $taskReady=$true
                break
            } catch { Start-Sleep -Milliseconds 500 }
        }
        if (-not $taskReady) { throw "Service on $($taskEntry.Port) failed to start; inspect logs." }
    }
    $taskEntries | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $taskLogs 'service-pids.json') -Encoding UTF8
    Write-Output "MOHRSS mode: no simulated source server is started."
    Write-Output "Analysis: http://127.0.0.1:$PlatformPort/"
    Write-Output "Admin: http://127.0.0.1:$PlatformPort/admin"
} catch {
    foreach ($taskEntry in $taskEntries) {
        Stop-JobLensProcess -Entry $taskEntry -Root $taskRoot
    }
    throw
}
