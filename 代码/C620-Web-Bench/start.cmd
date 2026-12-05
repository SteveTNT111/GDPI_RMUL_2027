@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -Command "try { $s = Invoke-RestMethod -Uri 'http://127.0.0.1:18765/api/status' -TimeoutSec 1 -ErrorAction Stop; if ($s.PSObject.Properties['activeIds']) { exit 0 } } catch {} ; exit 1"
if not errorlevel 1 (
    start "" "http://127.0.0.1:18765/"
    exit /b 0
)
if not exist ".venv\Scripts\python.exe" (
    where py >nul 2>&1
    if errorlevel 1 (
        python -m venv .venv
    ) else (
        py -3 -m venv .venv
    )
    if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -c "import can; assert can.__version__ == '4.6.1'" >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -B server.py --open
if errorlevel 1 goto failed
exit /b 0

:failed
echo Could not start C620 Web Bench. Check Python, dependencies, and port 18765.
pause
exit /b 1
