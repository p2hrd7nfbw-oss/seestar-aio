@echo off
rem Installs the Seestar launcher so it starts every time you sign in to Windows, and starts it now.
rem It starts through a tiny hidden script (launcher-hidden.vbs) that runs launcher.py with the same Python as start.bat, and keeps any error in launcher_start.log.
cd /d "%~dp0"
schtasks /Create /TN "SeestarLauncher" /TR "wscript.exe \"%~dp0launcher-hidden.vbs\"" /SC ONLOGON /RL LIMITED /F
if errorlevel 1 (echo Could not create the task. Try again by right-clicking and choosing Run as administrator. & pause & exit /b 1)
schtasks /Run /TN "SeestarLauncher"
echo.
echo Done. The launcher is running hidden and will start with Windows. Claude can now start, stop and restart the app.
echo If Claude says it still cannot reach it, send the contents of launcher_start.log, in the app folder.
pause
