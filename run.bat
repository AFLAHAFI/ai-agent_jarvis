@echo off
title Kuttichathan
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo ========================================================
echo               STARTING KUTTICHATHAN
echo ========================================================
echo.
".venv\Scripts\python.exe" main.py
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [Kuttichathan exited with code %ERRORLEVEL%]
    pause
)
