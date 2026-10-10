@echo off
rem Start the desktop app (real STT + correction when setup.bat has finished, otherwise Mock).
chcp 65001 >nul
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-RestMethod http://localhost:11434/api/version -TimeoutSec 2 | Out-Null } catch { $o = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama app.exe'; if (Test-Path $o) { Start-Process $o; Start-Sleep 5 } }"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\scripts\desktop.ps1"
echo.
pause
