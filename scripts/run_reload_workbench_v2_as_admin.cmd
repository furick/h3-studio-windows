@echo off
chcp 65001 >nul
echo =====================================================================
echo   H3 Workbench v2 Service Reload (Tela + Workbench + ComfyUI)
echo =====================================================================
powershell -NoProfile -ExecutionPolicy Bypass -File "D:\Projects\video_gen\scripts\reload_workbench_v2_services.ps1"
echo.
pause
