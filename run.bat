@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] venv not found: %CD%\.venv
    echo Run setup.bat first.
    pause
    exit /b 1
)

if not exist "web\dist\index.html" (
    echo [INFO] Building frontend...
    pushd web
    call npm run build
    popd
    if not exist "web\dist\index.html" (
        echo [ERROR] Frontend build failed. Check Node.js.
        pause
        exit /b 1
    )
)

set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
echo Starting...
".venv\Scripts\python.exe" desktop_entry.py
set RC=%ERRORLEVEL%

if not "%RC%"=="0" (
    echo.
    echo [ERROR] Exit code %RC%
    pause
)
exit /b %RC%
