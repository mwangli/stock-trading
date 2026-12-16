@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONPATH=%CD%\src"
set "STOCK_CORE_HOST=127.0.0.1"
set "STOCK_CORE_MODE=server"
set "STOCK_CORE_CONSOLE_LOG=1"
set "PYTHONUTF8=1"
set "PYTHONUNBUFFERED=1"
echo Starting Stock Core...
"%CD%\.venv\Scripts\python.exe" -m stock_trading.runtime.server
echo Stock Core stopped. Press any key to close.
pause >nul
