param([int]$WebPort = 8104, [int]$TcpPort = 9104)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw '请按README先建立Python虚拟环境并安装依赖。' }
$runningPorts = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in @($WebPort, $TcpPort) }
if ($runningPorts) { throw "端口 $WebPort 或 $TcpPort 已被占用。请先检查已有服务，或选择其他端口。" }
$logPath = Join-Path $projectRoot 'logs'
New-Item -ItemType Directory -Force -Path $logPath | Out-Null
$proc = Start-Process -FilePath $pythonPath -ArgumentList @('-m','scripts.run','--port',"$WebPort",'--tcp-port',"$TcpPort") -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logPath 'launch.stdout.log') -RedirectStandardError (Join-Path $logPath 'launch.stderr.log') -PassThru
@{ pid = $proc.Id; startUtc = $proc.StartTime.ToUniversalTime().ToString('o'); python = $pythonPath; port = $WebPort } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $logPath 'local-process.json') -Encoding UTF8
$ready = $false
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    Start-Sleep -Milliseconds 250
    if ($proc.HasExited) { throw '启动失败，请检查 logs/launch.stderr.log。' }
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$WebPort/health" -TimeoutSec 1
        if ($health.ok) { $ready = $true; break }
    } catch { }
}
if (-not $ready) { throw '服务未在期限内就绪，请检查启动日志。' }
Write-Host "已启动：http://127.0.0.1:$WebPort"
Write-Host "局域网设备使用本机IPv4地址和端口 $WebPort；README包含连接检查步骤。"
