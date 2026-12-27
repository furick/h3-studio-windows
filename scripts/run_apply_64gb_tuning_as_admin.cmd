@echo off
chcp 65001 >nul
echo =====================================================================
echo   64 GB RAM Tuning Apply (ComfyUI + WanGP Profile 0 + Workbench)
echo =====================================================================
powershell -NoProfile -ExecutionPolicy Bypass -File "D:\Projects\video_gen\scripts\apply_64gb_tuning.ps1"
echo.
pause
