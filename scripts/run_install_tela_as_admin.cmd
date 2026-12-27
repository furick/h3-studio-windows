@echo off
chcp 65001 >nul
echo ============================================================
echo   Install Tela Service (127.0.0.1:8765) ^& Reload Stack
echo ============================================================
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "D:\Projects\video_gen\scripts\install_tela_and_reload_services.ps1"
echo.
echo Exit code: %ERRORLEVEL%
pause
