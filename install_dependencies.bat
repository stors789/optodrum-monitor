@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
    echo [INFO] Installing dependencies with Python launcher...
    py -3 -m pip install --upgrade pip
    if errorlevel 1 goto :failed
    py -3 -m pip install -r requirements.txt
    if errorlevel 1 goto :failed
    goto :success
)

where python >nul 2>nul
if %errorlevel%==0 (
    echo [INFO] Installing dependencies with python...
    python -m pip install --upgrade pip
    if errorlevel 1 goto :failed
    python -m pip install -r requirements.txt
    if errorlevel 1 goto :failed
    goto :success
)

echo [ERROR] Python was not found. Install 64-bit Python 3.10 or newer and enable "Add Python to PATH".
goto :end

:failed
echo.
echo [ERROR] Dependency installation failed. Review the messages above.
goto :end

:success
echo.
echo [OK] Dependencies installed successfully.

:end
echo.
pause
endlocal
