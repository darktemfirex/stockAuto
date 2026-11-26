@echo off
cd /d "%~dp0"
python -B stock_web.py --port 0 --open
if errorlevel 1 pause
