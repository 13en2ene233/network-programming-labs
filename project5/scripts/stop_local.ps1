$ErrorActionPreference='Stop'
$taskRoot=Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'service_helpers.ps1')
$taskPidFile=Join-Path $taskRoot 'logs\service-pids.json'
if (-not (Test-Path -LiteralPath $taskPidFile)) { Write-Output 'No recorded project services.'; exit }
$taskEntries=Get-Content -LiteralPath $taskPidFile -Raw | ConvertFrom-Json
foreach ($taskEntry in $taskEntries) {
    Stop-JobLensProcess -Entry $taskEntry -Root $taskRoot
}
