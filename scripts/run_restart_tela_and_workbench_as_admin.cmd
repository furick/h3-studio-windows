@echo off
chcp 65001 >nul
echo =====================================================================
echo   Restart Tela (8765) + WanGP Workbench (7862) for v2.3
echo =====================================================================
powershell -NoProfile -ExecutionPolicy Bypass -File "D:\Projects\video_gen\scripts\restart_tela_and_workbench.ps1"
echo.
pause
