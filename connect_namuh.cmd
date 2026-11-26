@echo off
cd /d "%~dp0"
python -B stock_web.py --mode live --port 0 --open --prompt-credentials
if errorlevel 1 pause
