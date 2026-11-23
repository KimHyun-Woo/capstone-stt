@echo off
setlocal
if not exist "%~dp0.venv\Scripts\python.exe" (
  >&2 echo Runtime missing. Run setup.ps1 first.
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -I -X utf8 "%~dp0scripts\run_engine.py" --cli %*
exit /b %errorlevel%
