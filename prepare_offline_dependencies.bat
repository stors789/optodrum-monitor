@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo [INFO] This script must run on an INTERNET-CONNECTED Windows PC.
echo [INFO] Use the same 64-bit Python minor version as the offline PC.
echo.

where py >nul 2>nul
if %errorlevel%==0 (
    set "PYTHON_CMD=py -3"
    goto :prepare
)

where python >nul 2>nul
if %errorlevel%==0 (
    set "PYTHON_CMD=python"
    goto :prepare
)

echo [ERROR] Python 3 was not found.
goto :end

:prepare
if not exist wheels mkdir wheels
echo [INFO] Building/downloading offline wheel packages...
%PYTHON_CMD% -m pip install --upgrade pip setuptools wheel
if errorlevel 1 goto :failed
%PYTHON_CMD% -m pip wheel --wheel-dir wheels -r requirements.txt
if errorlevel 1 goto :failed
echo.
echo [OK] Offline packages are ready in the wheels folder.
echo Copy this ENTIRE project folder to the offline PC.
goto :end

:failed
echo.
echo [ERROR] Failed to prepare offline packages. Review the messages above.

:end
echo.
pause
endlocal
