@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ==========================================
echo   Tidelex - Dev Setup (source)
echo ==========================================
echo.

rem ---- Step 1: Python venv ----
if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed. Make sure Python 3.11+ is installed.
        pause
        exit /b 1
    )
) else (
    echo [1/3] Virtual environment exists
)

rem ---- Step 2: Python deps ----
echo [2/3] Installing Python packages...
".venv\Scripts\python.exe" -m pip install -q --upgrade pip
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Package install failed. Check network access.
    pause
    exit /b 1
)

rem ---- Step 3: Frontend ----
echo [3/3] Installing and building frontend...
pushd web
if not exist "node_modules" (
    call npm install
    if errorlevel 1 (
        echo [ERROR] npm install failed. Check Node.js 20+.
        popd
        pause
        exit /b 1
    )
)
call npm run build
popd

echo.
echo ==========================================
echo   Done. Double-click run.bat to start.
echo   Build the desktop exe: .venv\Scripts\python scripts\build_desktop.py
echo ==========================================
pause
