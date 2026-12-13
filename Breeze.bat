@echo off
rem Breeze Workspace launcher: double-click this file. It runs scripts\go.py with this project's own Python.
rem Options are passed on, for example:  Breeze.bat evening   or   Breeze.bat --plan
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo The virtual environment .venv was not found in %CD%
  echo Open a terminal in this folder and create it first, or run python scripts\go.py from the terminal you normally use.
  echo.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" scripts\go.py %*
set "CODE=%ERRORLEVEL%"
echo.
pause
exit /b %CODE%
