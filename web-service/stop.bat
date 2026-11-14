@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Web environment not found. Close the running app window if necessary.
  if not defined STT_NO_PAUSE pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -X utf8 -m stt_service.windows_launcher --root "%~dp0." stop %*
set "STT_STOP_RESULT=%ERRORLEVEL%"
if not defined STT_NO_PAUSE pause
exit /b %STT_STOP_RESULT%
