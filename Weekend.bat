@echo off
REM Step 46: the weekend run (Saturday and Sunday). Double-click it, or run Weekend.bat from the project folder.
REM First enter the Breeze session key for today the usual way (Breeze.bat), and close the workspace window.
cd /d "%~dp0"
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
title Breeze weekend run
python scripts\weekend.py %*
echo.
pause
