@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PSModulePath=%SystemRoot%\System32\WindowsPowerShell\v1.0\Modules;%ProgramFiles%\WindowsPowerShell\Modules"
pushd "%~dp0." || exit /b 1
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0web-service\windows\root-setup.ps1" %*
set "STT_ROOT_SETUP_RESULT=%ERRORLEVEL%"
popd
if not defined STT_NO_PAUSE pause
exit /b %STT_ROOT_SETUP_RESULT%
