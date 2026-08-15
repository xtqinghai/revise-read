@echo off
setlocal

set "APP_DIR=%~dp0"
set "PYTHONW=%APP_DIR%.venv\Scripts\pythonw.exe"

if not exist "%PYTHONW%" (
    echo Python virtual environment was not found:
    echo %PYTHONW%
    echo Install the project dependencies first. See README.md.
    pause
    exit /b 1
)

if /i "%~1"=="--check" (
    echo OK
    exit /b 0
)

start "" /D "%APP_DIR%" "%PYTHONW%" -m reading_notes
exit /b 0
