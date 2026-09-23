param([switch]$CheckOnly)

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$runnerPath = Join-Path $projectRoot 'stock-scanner.ps1'

function Invoke-CheckedPython {
    param([string[]]$Arguments)
    & $pythonPath @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Python command failed (exit $LASTEXITCODE). Deployment stopped." }
}

if (-not $CheckOnly) {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run this script in an Administrator PowerShell window on the Windows VPS.'
    }
}
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw 'Python environment missing. Run install.cmd in this folder first.'
}
if (-not (Test-Path -LiteralPath (Join-Path $projectRoot '.env'))) {
    throw 'Missing .env. Keep the existing VPS Telegram configuration in this folder.'
}

$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    $configCheck = @'
from pathlib import Path
from stock_scanner.config import load_env_file, load_settings, env
load_env_file(Path('.env'))
missing = [key for key in ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID') if not env(key)]
if missing:
    raise SystemExit('Missing configuration: ' + ', '.join(missing))
if not load_settings('config/settings.toml').get('telegram', {}).get('enabled'):
    raise SystemExit('Set telegram.enabled = true in config/settings.toml')
print('TELEGRAM_CONFIG_OK')
'@
    Invoke-CheckedPython -Arguments @('-c', $configCheck)
    Invoke-CheckedPython -Arguments @('-m', 'unittest', 'discover', '-s', 'tests', '-v')
    if ($CheckOnly) {
        Write-Host 'CHECK_OK (no scheduled tasks changed; no messages sent)'
        return
    }
    Invoke-CheckedPython -Arguments @('-m', 'stock_scanner.cli', 'refresh-universe', '--market', 'all')

    $shellPath = Join-Path $PSHOME 'powershell.exe'
    if (-not (Test-Path -LiteralPath $shellPath)) {
        $shellPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    }
    $action = New-ScheduledTaskAction -Execute $shellPath `
        -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$runnerPath`" run --market all" `
        -WorkingDirectory $projectRoot
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
        -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    $taskName = 'KRX-Stock-Scanner'
    $existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($existing -and $existing.State -eq 'Running') {
        Stop-ScheduledTask -TaskName $taskName
    }
    Register-ScheduledTask -TaskName $taskName -Action $action `
        -Trigger (New-ScheduledTaskTrigger -AtStartup) -Settings $settings `
        -User 'SYSTEM' -RunLevel Highest -Force | Out-Null

    # Schedule after the Korean close even if the VPS clock uses another zone.
    $koreaZone = [TimeZoneInfo]::FindSystemTimeZoneById('Korea Standard Time')
    $koreaNow = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $koreaZone)
    $koreaClose = [DateTime]::SpecifyKind($koreaNow.Date.AddHours(16).AddMinutes(40), [DateTimeKind]::Unspecified)
    $localClose = [TimeZoneInfo]::ConvertTime($koreaClose, $koreaZone, [TimeZoneInfo]::Local)
    $refreshAction = New-ScheduledTaskAction -Execute $shellPath `
        -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$runnerPath`" refresh-universe --market all" `
        -WorkingDirectory $projectRoot
    Register-ScheduledTask -TaskName 'KRX-Stock-Universe' -Action $refreshAction `
        -Trigger (New-ScheduledTaskTrigger -Daily -At $localClose) -Settings $settings `
        -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    Write-Host 'DEPLOY_REGISTERED'
    Get-ScheduledTask -TaskName $taskName, 'KRX-Stock-Universe' | Select-Object TaskName, State
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
