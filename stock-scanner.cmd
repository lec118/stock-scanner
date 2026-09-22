@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%CD%\src"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m stock_scanner.cli %*
) else (
  python -m stock_scanner.cli %*
)
exit /b %errorlevel%

