@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" python -m venv .venv
set "PYTHONPATH=%CD%\src"
".venv\Scripts\python.exe" -m unittest discover -s tests -v
if errorlevel 1 exit /b %errorlevel%
".venv\Scripts\python.exe" -m compileall -q src tests
if errorlevel 1 exit /b %errorlevel%
echo INSTALL_AND_TEST_OK (no external packages)

