@echo off
cd /d "%~dp0"
netstat -ano | findstr /R /C:"127.0.0.1:18765 .*LISTENING" >nul
if errorlevel 1 (
  start "" pythonw -B stock_web.py --port 18765
  timeout /t 3 /nobreak >nul
)
start "" "http://127.0.0.1:18765/stockauto/balance"
