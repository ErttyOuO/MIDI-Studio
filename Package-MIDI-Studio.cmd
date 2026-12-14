@echo off
setlocal
pushd "%~dp0" || exit /b 1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0package.ps1" %*
set "result=%errorlevel%"
popd
if "%~1"=="" pause
exit /b %result%
