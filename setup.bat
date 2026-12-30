@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ==========================================
echo   Tidelex - Dev Setup (source)
echo ==========================================
echo.

rem ---- Step 1: Python venv ----
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.11+ is required. Install it from https://www.python.org/downloads/
    pause
    exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
) else (
    echo [1/3] Virtual environment exists
)

rem ---- Step 2: Python deps ----
echo [2/3] Installing Python packages...
".venv\Scripts\python.exe" -m pip install -q --upgrade pip
if errorlevel 1 (
    echo [ERROR] pip upgrade failed. Check network access.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Package install failed. Check network access.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -q -r requirements-dev.txt
if errorlevel 1 (
    echo [ERROR] Dev package install failed. Check network access.
    pause
    exit /b 1
)

rem ---- Step 3: Frontend ----
echo [3/3] Installing and building frontend...
set "NODE_MAJOR="
for /f "tokens=1 delims=." %%v in ('node -v 2^>nul') do set "NODE_MAJOR=%%v"
if defined NODE_MAJOR set "NODE_MAJOR=%NODE_MAJOR:v=%"
if not defined NODE_MAJOR (
    echo [ERROR] Node.js 20+ is required. Install it from https://nodejs.org/
    pause
    exit /b 1
)
if %NODE_MAJOR% LSS 20 (
    echo [ERROR] Node.js 20+ is required. Current major version: %NODE_MAJOR%
    pause
    exit /b 1
)
pushd web
call npm ci
if errorlevel 1 (
    echo [ERROR] npm ci failed. Check network access.
    popd
    pause
    exit /b 1
)
call npm run build
if errorlevel 1 (
    echo [ERROR] Frontend build failed.
    popd
    pause
    exit /b 1
)
popd

echo.
echo ==========================================
echo   Done. Double-click run.bat to start.
echo   Build the desktop exe: .venv\Scripts\python scripts\build_desktop.py
echo ==========================================
pause
