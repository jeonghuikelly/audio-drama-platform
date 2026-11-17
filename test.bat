@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".venv-win\Scripts\python.exe" call setup.bat /nopause
".venv-win\Scripts\python.exe" -m pytest -q
pause
