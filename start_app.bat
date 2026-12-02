@echo off
cd /d "%~dp0"
echo Starting Passport Photo Station on http://127.0.0.1:8000 ...
start "" "http://127.0.0.1:8000"
py -m uvicorn server:app --host 127.0.0.1 --port 8000
pause
