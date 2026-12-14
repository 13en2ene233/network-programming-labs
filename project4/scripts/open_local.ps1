param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$siteUrl = 'http://127.0.0.1:8104'

try {
    $alreadyRunning = $false
    try {
        $health = Invoke-RestMethod -Uri "$siteUrl/health" -TimeoutSec 2
        $sitePage = Invoke-WebRequest -Uri $siteUrl -UseBasicParsing -TimeoutSec 2
        $alreadyRunning = ($health.ok -eq $true -and $health.tcp -eq $true -and $sitePage.Content.Contains('id="swirl-background"') -and $sitePage.Content.Contains('src="/js/app.js"'))
    } catch {
        $alreadyRunning = $false
    }

    if ($alreadyRunning) {
        Write-Host '大厅已经运行，直接打开网页。'
    } else {
        & (Join-Path $PSScriptRoot 'start_local.ps1')
    }

    if (-not $NoBrowser) {
        Start-Process -FilePath $siteUrl
    }
    Write-Host "大厅地址：$siteUrl"
    Write-Host '关闭浏览器不会停止服务；停止方法见 README。'
} catch {
    Write-Host "启动失败：$($_.Exception.Message)" -ForegroundColor Red
    Write-Host '请检查项目依赖、端口和 logs/launch.stderr.log。'
    exit 1
}

