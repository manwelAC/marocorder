@echo off
setlocal
set "PROJECT_DIR=%~dp0"
set "PYTHONPATH=%PROJECT_DIR%src"
if exist "%PROJECT_DIR%.venv\Scripts\pythonw.exe" (
    start "" "%PROJECT_DIR%.venv\Scripts\pythonw.exe" -m macrocorder.main
) else (
    powershell -ExecutionPolicy Bypass -File "%PROJECT_DIR%run.ps1"
)
