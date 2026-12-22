@echo off
setlocal
if not "%~1"=="" exit /b 2
pushd "%~dp0.." || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo CEO Agent local Python environment is not available.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -B -X utf8 -m services.control_plane.owner_return
exit /b %ERRORLEVEL%
