@echo off
REM Start ecolm. Add -Mock for synthetic models: start.cmd -Mock
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1" %*
