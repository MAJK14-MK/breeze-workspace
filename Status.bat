@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" scripts\check_day.py
) else (
  python scripts\check_day.py
)
echo.
pause
