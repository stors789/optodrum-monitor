@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0verify_offline_bundle.ps1"
set "VERIFY_EXIT=%errorlevel%"
endlocal & exit /b %VERIFY_EXIT%
