@echo off
title APEX // EVO Telemetry probe
cd /d "%~dp0"
python ace_telemetry.py --probe
pause
