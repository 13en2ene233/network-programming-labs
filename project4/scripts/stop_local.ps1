$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$recordPath = Join-Path $projectRoot 'logs\local-process.json'
if (-not (Test-Path -LiteralPath $recordPath)) { Write-Host '没有本脚本启动的进程记录。'; exit 0 }
$record = Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
$proc = Get-Process -Id $record.pid -ErrorAction SilentlyContinue
if (-not $proc) { Write-Host '记录中的服务已经退出。'; exit 0 }
if ($proc.Path -ne $record.python -or $proc.StartTime.ToUniversalTime().ToString('o') -ne $record.startUtc) { throw '进程身份已变化，拒绝停止。' }
Stop-Process -Id $proc.Id
Write-Host '已停止本项目服务。未完成比赛将在下次启动时标记中断。'
