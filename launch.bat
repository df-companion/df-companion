@echo off
setlocal
cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"
set "REQ_STAMP=.venv\.requirements.installed"

if not exist "%VENV_PY%" (
    echo [DF Companion] Creating Python virtual environment...
    where py >nul 2>nul
    if not errorlevel 1 (
        py -3.11 -m venv .venv
        if errorlevel 1 py -m venv .venv
    ) else (
        python -m venv .venv
    )
    if not exist "%VENV_PY%" (
        echo [DF Companion] ERROR: Could not create .venv. Please install Python 3.11+.
        pause
        exit /b 1
    )
)

if not exist "%REQ_STAMP%" (
    echo [DF Companion] Installing dependencies from requirements.txt...
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [DF Companion] ERROR: Dependency installation failed.
        pause
        exit /b 1
    )
    type nul > "%REQ_STAMP%"
)

"%VENV_PY%" run.py %*
endlocal
