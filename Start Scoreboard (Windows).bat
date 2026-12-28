@echo off
rem Double-click to start the scoreboard. It runs from an icon by the clock.
title CBL Broadcast Score
cd /d "%~dp0"
set "PY="
python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set "PY=python"
if not defined PY py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set "PY=py -3"
if not defined PY goto missing
%PY% launcher.py
if errorlevel 1 pause
exit /b
:missing
echo The scoreboard needs Python 3.11 or newer. Install it from python.org, then open this again.
pause
