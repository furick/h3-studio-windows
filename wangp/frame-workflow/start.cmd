@echo off
setlocal
set "PYTHONDONTWRITEBYTECODE=1"
cd /d "%~dp0"
"%~dp0..\venv\Scripts\python.exe" -u launcher.py
if errorlevel 1 pause
