@echo off
title Muscle Factory Gym System

:: ============================================================
:: Muscle Factory Gym System - Startup Launcher
:: Place a shortcut to this file in your Windows Startup folder:
::   Win + R  ->  shell:startup  ->  paste shortcut here
:: ============================================================

cd /d "%~dp0"

echo [GYM] Starting Muscle Factory Gym System...

:: --- Start the .NET fingerprint scanner service in a separate window ---
:: Adjust the path below if your build output is in a different folder.
set SCANNER_EXE=..\SecuGenScannerServiceNew\SecuGenScannerServiceNew\bin\Release\net8.0\SecuGenScannerServiceNew.exe
if exist "%SCANNER_EXE%" (
    echo [GYM] Starting fingerprint scanner service...
    start "SecuGen Scanner" /min "%SCANNER_EXE%"
    timeout /t 3 /nobreak >nul
) else (
    echo [GYM] WARNING: Scanner service not found at %SCANNER_EXE%
    echo [GYM] Start it manually from Visual Studio or adjust the path above.
)

:: --- Activate virtual environment and start Flask ---
if exist ".venv\Scripts\activate.bat" (
    call .venv\Scripts\activate.bat
) else if exist "venv\Scripts\activate.bat" (
    call venv\Scripts\activate.bat
) else (
    echo [GYM] WARNING: No virtual environment found. Using system Python.
)

echo [GYM] Starting Flask app on http://localhost:5000 ...
start "Muscle Factory Flask" /min python app.py

:: --- Wait for Flask to start, then open the browser ---
timeout /t 4 /nobreak >nul
start http://localhost:5000

echo [GYM] System started. Close this window if everything looks good.
