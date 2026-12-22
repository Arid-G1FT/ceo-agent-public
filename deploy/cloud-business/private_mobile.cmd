@echo off
setlocal
set "mobile_ssh=%SystemRoot%\System32\OpenSSH\ssh.exe"
if not exist "%mobile_ssh%" set "mobile_ssh=%ProgramFiles%\Git\usr\bin\ssh.exe"
if not exist "%mobile_ssh%" (
  echo Install the Windows OpenSSH Client and run this launcher again.
  pause
  exit /b 1
)
set "mobile_instance=00000000-0000-4000-8000-000000000014@ssh.railway.com"
if "%mobile_instance%"=="00000000-0000-4000-8000-000000000014@ssh.railway.com" (
  echo Configure and independently verify an isolated Railway service instance and task before using this public launcher.
  exit /b 1
)
set "mobile_pair_action=issue"
set "mobile_find=set -- $(find /tmp -maxdepth 1 -type d -user root -perm 0755 -name 'ceo-release-*'); test $# -eq 1"
if /i "%~1"=="status" goto status
if /i "%~1"=="issue" goto issue
if /i "%~1"=="open" goto open
if /i "%~1"=="report" goto report
if /i "%~1"=="lease" goto lease
if /i "%~1"=="lease-status" goto lease_status
if /i "%~1"=="lease-stop" goto lease_stop
echo CEO Agent private mobile validation
echo 1. Show pairing code and start a private phone session
echo 2. Show cloud readiness only
echo 3. Issue a new pairing code
echo 4. Exit
echo 5. Pair the task and its latest completed project report and start a private session
echo 6. Pair task and report, login, then choose a two-hour private cloud session
echo 7. Show remaining private session time
echo 8. Stop the two-hour private cloud session now
choice /c 12345678 /n /m "Choose 1 through 8: "
if errorlevel 8 goto lease_stop
if errorlevel 7 goto lease_status
if errorlevel 6 goto lease
if errorlevel 5 goto report
if errorlevel 4 exit /b 0
if errorlevel 3 goto issue
if errorlevel 2 goto status
goto open
:report
set "mobile_pair_action=issue-report"
:open
"%mobile_ssh%" -tt "%mobile_instance%" "%mobile_find% && python -B $1/private_mobile.py %mobile_pair_action% 00000000-0000-4000-8000-000000000001 && exec python -B $1/private_mobile.py open"
goto finish
:status
"%mobile_ssh%" -tt "%mobile_instance%" "%mobile_find% && exec python -B $1/private_mobile.py status"
goto finish
:issue
"%mobile_ssh%" -tt "%mobile_instance%" "%mobile_find% && exec python -B $1/private_mobile.py issue 00000000-0000-4000-8000-000000000001"
goto finish
:lease
"%mobile_ssh%" -tt "%mobile_instance%" "%mobile_find% && exec python -B $1/private_mobile.py lease 00000000-0000-4000-8000-000000000001"
goto finish
:lease_status
"%mobile_ssh%" -tt "%mobile_instance%" "%mobile_find% && exec python -B $1/private_mobile.py lease-status"
goto finish
:lease_stop
"%mobile_ssh%" -tt "%mobile_instance%" "%mobile_find% && exec python -B $1/private_mobile.py lease-stop"
:finish
set "mobile_result=%errorlevel%"
if not "%mobile_result%"=="0" echo SSH or the private session ended with code %mobile_result%. See PRIVATE_MOBILE.md.
if "%~1"=="" pause
exit /b %mobile_result%
