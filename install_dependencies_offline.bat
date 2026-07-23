@echo off
rem Backward-compatible alias. The complete offline setup also installs Python when needed.
call "%~dp0setup_offline_windows.bat"
exit /b %errorlevel%
