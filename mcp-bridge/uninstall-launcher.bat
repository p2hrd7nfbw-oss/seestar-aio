@echo off
schtasks /End /TN "SeestarLauncher" >nul 2>nul
schtasks /Delete /TN "SeestarLauncher" /F
echo The launcher is removed. (You can delete launcher_key.txt too.)
pause
