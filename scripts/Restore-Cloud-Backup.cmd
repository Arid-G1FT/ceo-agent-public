@echo off
setlocal
"%~dp0..\.venv\Scripts\python.exe" -B -X utf8 "%~dp0offsite_restore_operator.py"
set "drill_result=%ERRORLEVEL%"
if "%drill_result%"=="1" pause
exit /b %drill_result%
