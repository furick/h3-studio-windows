@echo off
chcp 65001 >nul
echo =====================================================================
echo   Restart WanGP Workbench Only (127.0.0.1:7862)
echo =====================================================================
powershell -NoProfile -ExecutionPolicy Bypass -File "D:\Projects\video_gen\scripts\restart_workbench_only.ps1"
echo.
pause
