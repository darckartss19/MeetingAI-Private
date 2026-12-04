@echo off
setlocal
set "PYTHONPATH="
set "PYTHONHOME="
set "PYTHONNOUSERSITE=1"
cd /d "%~dp0"
"%~dp0..\.venv\Scripts\python.exe" -m app.web --opera
if errorlevel 1 pause
