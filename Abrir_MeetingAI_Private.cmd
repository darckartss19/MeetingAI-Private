@echo off
setlocal
set "PYTHONPATH="
set "PYTHONHOME="
set "PYTHONNOUSERSITE=1"
cd /d "%~dp0"
start "" "%~dp0..\.venv\Scripts\pythonw.exe" -m app.native
