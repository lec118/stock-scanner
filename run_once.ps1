$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $Root
& .\stock-scanner.ps1 sync-today
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& .\stock-scanner.ps1 run --once

