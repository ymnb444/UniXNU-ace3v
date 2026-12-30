@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build-and-deploy.ps1" %*
set RC=%ERRORLEVEL%
echo.
if %RC% NEQ 0 (echo Failed with exit code %RC%) else (echo Completed.)
pause
exit /b %RC%
