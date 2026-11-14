@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Run setup.bat first.
  if not defined STT_NO_PAUSE pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -X utf8 -m stt_service.windows_launcher --root "%~dp0." run %*
set "STT_RUN_RESULT=%ERRORLEVEL%"
if not "%STT_RUN_RESULT%"=="0" if not defined STT_NO_PAUSE pause
exit /b %STT_RUN_RESULT%
