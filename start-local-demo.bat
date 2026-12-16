@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Project virtual environment not found. Set up the project first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" demo_launcher.py --show-more-demo
if errorlevel 1 pause
