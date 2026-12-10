@echo off
title APEX // EVO Telemetry
cd /d "%~dp0"
where python >nul 2>nul || (echo Python was not found. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH". & pause & exit /b 1)
python ace_telemetry.py %*
pause
