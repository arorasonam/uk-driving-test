@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" run.py --dashboard --input-source google --open-dashboard
) else (
  py -3.12 run.py --dashboard --input-source google --open-dashboard
)
