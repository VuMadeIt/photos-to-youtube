@echo off
title Photos to YouTube
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python is not installed. Installing it now...
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
  echo.
  echo Done. Close this window and double-click start.bat again.
  pause
  exit /b
)

if not exist ".venv\Scripts\python.exe" (
  echo First run: setting things up. This takes a minute or two.
  %PY% -m venv .venv || goto :fail
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :fail
rem Start with Windows so a restart doesn't stop the cleanup. Delete this file to turn that off.
set "AUTOSTART=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Photos to YouTube.bat"
if not exist "%AUTOSTART%" > "%AUTOSTART%" echo @start "Photos to YouTube" /min cmd /c ""%~f0""
".venv\Scripts\python.exe" -m p2y
pause
exit /b

:fail
echo.
echo Setup failed. The message above says why.
pause
