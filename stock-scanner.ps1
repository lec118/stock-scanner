$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

# Protect against accidental local background daemon execution (prevents duplicate Telegram alerts with Linux VPS)
if ($args.Count -gt 0 -and $args[0] -eq 'run' -and ($args -notcontains '--once') -and (-not $env:ALLOW_LOCAL_SCANNER)) {
    Write-Host "[Safety Guard] Local background daemon execution is blocked to avoid duplicate alerts with the Linux VPS."
    Write-Host "To execute a single manual scan locally, use: .\stock-scanner.ps1 run --once"
    Write-Host "To force start the local daemon, set: `$env:ALLOW_LOCAL_SCANNER='1'"
    exit 0
}

$env:PYTHONPATH = Join-Path $Root 'src'
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) { $Python = 'python' }
& $Python -m stock_scanner.cli @args
exit $LASTEXITCODE
