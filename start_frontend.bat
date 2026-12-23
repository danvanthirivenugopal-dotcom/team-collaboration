@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [Error] Virtual environment .venv not found in "%~dp0".
    exit /b 1
)
".venv\Scripts\python.exe" -m backend.scripts.run_services frontend %*
