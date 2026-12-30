@echo off
setlocal
cd /d "%~dp0" || exit /b 1
py -3.14 -m venv .venv || goto failed
where uv >nul 2>&1 || goto online
uv pip install --offline --python ".venv\Scripts\python.exe" -r requirements.txt && goto ready
:online
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
:ready
echo StockWatch is ready. Open start.cmd.
exit /b 0
:failed
echo Setup failed. Check Python 3.14, the Python launcher and network access.
pause
exit /b 1
