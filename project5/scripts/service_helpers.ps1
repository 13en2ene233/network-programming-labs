function Stop-JobLensProcess {
    param($Entry,[string]$Root)
    $taskProc=Get-Process -Id $Entry.Pid -ErrorAction SilentlyContinue
    $taskInfo=Get-CimInstance Win32_Process -Filter "ProcessId=$($Entry.Pid)" -ErrorAction SilentlyContinue
    $taskSaved=([datetime]$Entry.Created).ToUniversalTime()
    if (-not $taskProc -or -not $taskInfo -or -not $taskProc.StartTime -or -not $taskInfo.CommandLine -or $taskProc.StartTime.ToUniversalTime().Ticks -ne $taskSaved.Ticks -or -not $taskInfo.CommandLine.Contains($Entry.Module) -or -not $taskInfo.CommandLine.Contains($Root)) {
        Write-Output "Skipped PID $($Entry.Pid): absent or identity changed."
        return
    }
    # Windows venv 启动器可能生成实际监听端口的 Python 子进程。
    $taskChildren=Get-CimInstance Win32_Process -Filter "ParentProcessId=$($Entry.Pid)" -ErrorAction SilentlyContinue
    foreach ($taskChild in $taskChildren) {
        if ($taskChild.Name -eq 'python.exe' -and $taskChild.CommandLine -and $taskChild.CommandLine.Contains($Entry.Module) -and $taskChild.CommandLine.Contains($Root)) {
            Stop-Process -Id $taskChild.ProcessId -ErrorAction SilentlyContinue
        }
    }
    $taskStill=Get-Process -Id $Entry.Pid -ErrorAction SilentlyContinue
    if ($taskStill -and $taskStill.StartTime -and $taskStill.StartTime.ToUniversalTime().Ticks -eq $taskSaved.Ticks) { Stop-Process -Id $Entry.Pid -ErrorAction SilentlyContinue }
    Write-Output "Stopped project service $($Entry.Pid)."
}
