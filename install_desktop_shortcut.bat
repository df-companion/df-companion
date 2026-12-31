@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install_desktop_shortcut.ps1"
if errorlevel 1 (
    echo.
    echo [DF Companion] Shortcut installation failed.
    pause
    exit /b 1
)
echo.
pause
endlocal
