@echo off
setlocal
cd /d "%~dp0"
call stock-scanner.cmd sync-today
if errorlevel 1 exit /b %errorlevel%
call stock-scanner.cmd run --once

