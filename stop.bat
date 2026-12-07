@echo off
call "%~dp0web-service\stop.bat" %*
exit /b %ERRORLEVEL%
