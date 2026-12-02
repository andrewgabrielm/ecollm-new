@echo off
REM Stop ecolm (backend and UI); Ollama keeps running.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop.ps1"
