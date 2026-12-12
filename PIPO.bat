@echo off
REM Double-click to start PIPO (after running scripts\install.ps1 once).
cd /d "%~dp0"
".venv\Scripts\python.exe" -m pipo serve --app %*
