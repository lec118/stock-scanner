$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $Root
if (-not (Test-Path -LiteralPath '.venv')) {
    python -m venv .venv
}
$env:PYTHONPATH = Join-Path $Root 'src'
& .\.venv\Scripts\python.exe -m unittest discover -s tests -v
& .\.venv\Scripts\python.exe -m compileall -q src tests
if ($LASTEXITCODE -ne 0) { throw "검증 실패: $LASTEXITCODE" }
Write-Host 'INSTALL_AND_TEST_OK (no external packages)'
