@echo off
REM Double-click this file to start PrintBridge.
REM First run sets up a virtual environment and installs dependencies — that
REM takes a minute. Every run after that starts in a couple of seconds.

cd /d %~dp0

where python >nul 2>nul
if errorlevel 1 (
    echo Python is not installed, or not on PATH.
    echo Install it from https://python.org and check "Add Python to PATH" during setup.
    pause
    exit /b 1
)

if not exist venv (
    echo Setting up PrintBridge for the first time...
    python -m venv venv
)

call venv\Scripts\activate.bat
pip install -q -r requirements.txt
python scripts\get_7zip.py || echo 7-Zip could not be downloaded; only .zip driver packages will work.

echo.
echo Starting PrintBridge...
echo On this machine:      http://127.0.0.1:8000/
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4 Address"') do (
    echo From other devices:   http://%%a:8000/ ^(trim any leading space^)
)
echo Close this window to stop the server.
echo.

start "" cmd /c "timeout /t 2 >nul && start http://127.0.0.1:8000/"

uvicorn app.main:app --host 0.0.0.0 --port 8000

pause
