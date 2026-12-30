@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Run setup.cmd first.
    pause
    exit /b 1
)
py -3.14 -s -B -X utf8 -c "import desk" || goto failed
start "" pyw.exe -3.14 -s -B -X utf8 "%~dp0desk.py" || goto failed
exit /b 0
:failed
echo Could not start StockWatch. Run setup.cmd and check Python 3.14.
pause
exit /b 1
