@echo off
cd /d "%~dp0"
echo Launching Face AI Attendance System (Backend + Frontend)...
start "Face AI Backend" cmd /k ""%~dp0start_backend.bat" %*"
echo Waiting for Backend health check...
timeout /t 4 /nobreak >nul
start "Face AI Frontend" cmd /k ""%~dp0start_frontend.bat" %*"
echo Done! Check the opened windows or run: .\.venv\Scripts\python.exe -m backend.scripts.run_services status
