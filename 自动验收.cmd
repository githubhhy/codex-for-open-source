@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=python"
if exist "D:\anaconda3\python.exe" set "PYTHON=D:\anaconda3\python.exe"
"%PYTHON%" -B -X utf8 -m sim.verify_acceptance --report acceptance-report.json %*
set "RESULT=%errorlevel%"
pause
exit /b %RESULT%
