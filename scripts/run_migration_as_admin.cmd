@echo off
chcp 65001 > nul
echo ============================================================
echo   Video Gen Directory Migration + Servy Path Update
echo   Target: D:\Projects\video_gen
echo ============================================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "D:\Projects\video_gen\scripts\migrate_to_video_gen.ps1"
echo.
if errorlevel 1 (
    echo [ERROR] Migration failed or was not run as Administrator.
    echo Please RIGHT-CLICK this file and choose "Run as administrator".
) else (
    echo [DONE] Migration finished. Check log at:
    echo   D:\Projects\video_gen\_migration_backup\migration.log
)
echo.
pause
