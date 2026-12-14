@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" -Launch %*
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
