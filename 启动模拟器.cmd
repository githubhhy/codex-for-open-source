@echo off
setlocal
cd /d "%~dp0"
if exist "D:\anaconda3\python.exe" (
    "D:\anaconda3\python.exe" -X utf8 asip.py --gui %*
) else (
    python -X utf8 asip.py --gui %*
)
if errorlevel 1 pause

