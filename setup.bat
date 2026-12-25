@echo off
setlocal
cd /d "%~dp0"
title Seestar app setup
rem Finds Python (offers to install it), then setup_app.py asks the questions and installs the rest.
set "PYEXE="
set "PYARG="
call :find
if defined PYEXE goto run

echo This app needs Python 3.11 or newer (64-bit), and this PC does not have it yet.
where winget >nul 2>nul
if errorlevel 1 goto nopython
choice /c YN /m "Install Python 3.13 now"
if errorlevel 2 goto nopython
winget install -e --id Python.Python.3.13 --accept-package-agreements --accept-source-agreements
call :find
if defined PYEXE goto run

:nopython
echo.
echo Install Python from https://www.python.org/downloads/ and then run setup.bat again.
if "%~1"=="" pause
exit /b 1

:run
"%PYEXE%" %PYARG% setup_app.py %*
set "RESULT=%errorlevel%"
if "%~1"=="" pause
exit /b %RESULT%

:find
py -3 tools\find_python.py >nul 2>nul
if not errorlevel 1 (
  set "PYEXE=py"
  set "PYARG=-3"
  exit /b
)
call :try python
for /d %%D in ("%LocalAppData%\Programs\Python\Python3*") do call :try "%%~D\python.exe"
for /d %%D in ("%ProgramFiles%\Python3*") do call :try "%%~D\python.exe"
exit /b

:try
if defined PYEXE exit /b
"%~1" tools\find_python.py >nul 2>nul
if not errorlevel 1 set "PYEXE=%~1"
exit /b
