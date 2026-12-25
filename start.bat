@echo off
cd /d "%~dp0"
rem First launch: nothing is set up yet, so run the setup, which can also open the app.
if not exist config.json if not exist .venv\Scripts\python.exe (
  call setup.bat
  exit /b
)
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe desktop.py
) else (
  py desktop.py
)
if errorlevel 1 (
  echo.
  echo The app could not start. Running setup.bat again repairs a broken install.
  pause
)
