@echo off
setlocal
cd /d "%~dp0" || exit /b 1
py -3.14 -m venv .venv || goto failed
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
echo StockWatch is ready. Open start.cmd.
exit /b 0
:failed
echo Setup failed. Check Python 3.14, the Python launcher and network access.
pause
exit /b 1
