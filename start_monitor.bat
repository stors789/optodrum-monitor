@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

set "PYTHON_EXE="

where py >nul 2>nul
if !errorlevel!==0 (
    for /f "delims=" %%P in ('py -3.11 -c "import sys; print(sys.executable)" 2^>nul') do set "PYTHON_EXE=%%P"
)

if not defined PYTHON_EXE if exist "%LocalAppData%\Programs\Python\Python311\python.exe" (
    set "PYTHON_EXE=%LocalAppData%\Programs\Python\Python311\python.exe"
)

if not defined PYTHON_EXE if exist "%ProgramFiles%\Python311\python.exe" (
    set "PYTHON_EXE=%ProgramFiles%\Python311\python.exe"
)

if not defined PYTHON_EXE (
    where python >nul 2>nul
    if !errorlevel!==0 (
        for /f "delims=" %%P in ('python -c "import struct,sys; assert sys.version_info[:2] == (3,11) and struct.calcsize('P') * 8 == 64; print(sys.executable)" 2^>nul') do set "PYTHON_EXE=%%P"
    )
)

if not defined PYTHON_EXE (
    echo [ERROR] Python 3.11 64-bit was not found.
    echo Run setup_offline_windows.bat first.
    set "MONITOR_EXIT=9009"
    goto :finished
)

echo [INFO] Using "!PYTHON_EXE!"
"!PYTHON_EXE!" monitor.py
set "MONITOR_EXIT=!errorlevel!"

:finished
if not "!MONITOR_EXIT!"=="0" (
    echo.
    echo [ERROR] Optodrum Monitor exited with code !MONITOR_EXIT!.
    echo Check the message above and logs in the logs folder.
    pause
)
endlocal & exit /b %MONITOR_EXIT%
