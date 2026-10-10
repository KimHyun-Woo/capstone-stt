@echo off
rem One-click PC setup for capstone-stt (see midterm_eval\HANDOFF.md). Safe to run again.
chcp 65001 >nul
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0midterm_eval\scripts\setup_pc.ps1" %*
echo.
pause
