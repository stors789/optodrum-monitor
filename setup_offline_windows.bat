@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

echo ============================================================
echo  Optodrum Monitor - Offline Setup (Windows x64 / Python 3.11)
echo ============================================================
echo.

call verify_offline_bundle.bat
if errorlevel 1 (
    echo [ERROR] Offline bundle verification failed. Installation stopped.
    goto :failed
)

set "PYTHON_EXE="
where py >nul 2>nul
if !errorlevel!==0 (
    for /f "delims=" %%P in ('py -3.11 -c "import struct,sys; assert struct.calcsize('P') * 8 == 64; print(sys.executable)" 2^>nul') do set "PYTHON_EXE=%%P"
)

if not defined PYTHON_EXE if exist "%LocalAppData%\Programs\Python\Python311\python.exe" (
    set "PYTHON_EXE=%LocalAppData%\Programs\Python\Python311\python.exe"
)

if not defined PYTHON_EXE if exist "%ProgramFiles%\Python311\python.exe" (
    set "PYTHON_EXE=%ProgramFiles%\Python311\python.exe"
)

if defined PYTHON_EXE goto :python_ready

if not exist "offline_python\python-3.11.9-amd64.exe" (
    echo [ERROR] Python offline installer is missing.
    goto :failed
)

echo [INFO] Python 3.11 x64 was not found. Installing Python 3.11.9 for this user...
start /wait "" "offline_python\python-3.11.9-amd64.exe" /passive InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_pip=1 Include_test=0 Include_doc=0
if errorlevel 1 (
    echo [ERROR] Python installer returned an error.
    goto :failed
)

if exist "%LocalAppData%\Programs\Python\Python311\python.exe" (
    set "PYTHON_EXE=%LocalAppData%\Programs\Python\Python311\python.exe"
)

if not defined PYTHON_EXE (
    echo [ERROR] Python installation completed but python.exe was not found.
    goto :failed
)

:python_ready
echo [INFO] Using "!PYTHON_EXE!"
"!PYTHON_EXE!" -c "import struct,sys; assert sys.version_info[:2] == (3,11), sys.version; assert struct.calcsize('P') * 8 == 64, '32-bit Python is not supported'; print('[OK] Python', sys.version.split()[0], '64-bit')"
if errorlevel 1 goto :failed

echo [INFO] Installing dependencies only from the local wheels folder...
"!PYTHON_EXE!" -m pip install --disable-pip-version-check --no-index --find-links="%~dp0wheels" -r requirements.txt
if errorlevel 1 goto :failed

echo [INFO] Verifying imports...
"!PYTHON_EXE!" -c "import cv2, mss, numpy, pyautogui, pygetwindow, win32api; print('[OK] All required modules imported successfully')"
if errorlevel 1 goto :failed

echo.
echo [OK] Offline setup completed successfully.
echo You can now double-click start_monitor.bat.
goto :end

:failed
echo.
echo [ERROR] Offline setup did not complete. Review the messages above.

:end
echo.
pause
endlocal
