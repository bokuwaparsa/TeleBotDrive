@echo off
rem TeleBotDrive - start the server and mount the drive (Windows).
rem Daily-use entry point, also used by auto-start. Safe to run repeatedly:
rem if the server and the drive are already up, it just reports status.
rem
rem Settings are read from <repo>\.env (host, port, proxy, data dir).

setlocal EnableExtensions EnableDelayedExpansion
title TeleBotDrive

set "SCRIPT_DIR=%~dp0"
for %%i in ("%SCRIPT_DIR%..") do set "ROOT=%%~fi"
cd /d "%ROOT%"

set "HOST_=127.0.0.1"
set "PORT=8764"
set "DATA_DIR=%USERPROFILE%\.telebotdrive"
set "PROXY="
if exist "%ROOT%\.env" (
  for /f "usebackq tokens=1,* delims==" %%a in ("%ROOT%\.env") do (
    if /i "%%a"=="TELEBOTDRIVE_WEBDAV_HOST" set "HOST_=%%~b"
    if /i "%%a"=="TELEBOTDRIVE_WEBDAV_PORT" set "PORT=%%~b"
    if /i "%%a"=="TELEBOTDRIVE_PROXY" set "PROXY=%%~b"
    if /i "%%a"=="TELEBOTDRIVE_DATA_DIR" set "DATA_DIR=%%~b"
  )
)
rem only honor DATA_DIR from .env when it is an absolute Windows path
echo !DATA_DIR! | findstr /r /b /c:"[A-Za-z]:" >nul || set "DATA_DIR=%USERPROFILE%\.telebotdrive"
set "LOGDIR=!DATA_DIR!"
if not exist "!LOGDIR!\" mkdir "!LOGDIR!"

set "VPY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%VPY%" set "VPY=python"

rem --- 0/5 wait for the VPN proxy when one is configured ------------------------
if not defined PROXY goto no_proxy_check
set "PROXY_PORT="
for /f "delims=" %%i in ('powershell -NoProfile -Command "$u='%PROXY%'; $m=[regex]::Match($u,':(\d+)(/|$)'); $m.Groups[1].Value"') do set "PROXY_PORT=%%i"
if not defined PROXY_PORT goto no_proxy_check
echo Waiting for the VPN/proxy on port !PROXY_PORT! ^(set in TELEBOTDRIVE_PROXY^) ...
set /a TRIES=0
:wait_proxy
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort !PROXY_PORT! -State Listen -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"
if not errorlevel 1 goto proxy_ready
set /a TRIES+=1
if !TRIES! geq 90 (
  echo [FIX] The proxy on port !PROXY_PORT! is not running.
  echo       Start your VPN first, then run this script again.
  exit /b 1
)
ping -n 2 127.0.0.1 >nul
goto wait_proxy
:proxy_ready
echo       proxy is up.
:no_proxy_check

rem --- 1/5 server already running? ----------------------------------------------
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"
if not errorlevel 1 (
  echo TeleBotDrive server already running on port %PORT%.
  goto server_ready
)

echo Starting TeleBotDrive server (hidden) ...
powershell -NoProfile -Command "Start-Process -FilePath '%VPY%' -ArgumentList '-m','telebotdrive','serve' -WorkingDirectory '%ROOT%' -WindowStyle Hidden"

set /a TRIES=0
:wait_server
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"
if not errorlevel 1 goto server_started
set /a TRIES+=1
if !TRIES! geq 60 (
  echo [FIX] The server did not start within 60 s.
  echo       See the log: !LOGDIR!\debug.log
  exit /b 1
)
ping -n 2 127.0.0.1 >nul
goto wait_server

:server_started
echo       server is up on port %PORT%.

:server_ready
rem --- 2/5 rclone + WinFsp present? ----------------------------------------------
set "RCLONE=rclone"
for /f "delims=" %%i in ('where rclone 2^>nul') do ( set "RCLONE=%%i" & goto got_rclone )
:got_rclone
where rclone >nul 2>nul
if errorlevel 1 (
  echo [FIX] rclone is not installed. Install it with:
  echo        winget install Rclone.Rclone      ^(or scoop install rclone^)
  echo        then run this script again.
  exit /b 1
)
set "WINFSP_OK=0"
if exist "%ProgramFiles%\WinFsp" set "WINFSP_OK=1"
if exist "%ProgramFiles(x86)%\WinFsp" set "WINFSP_OK=1"
if "%WINFSP_OK%"=="0" (
  echo [FIX] WinFsp is not installed. Install it with:
  echo        winget install WinFsp.WinFsp     ^(one UAC prompt^)
  echo        then run this script again.
  exit /b 1
)

rem --- 3/5 session token ----------------------------------------------------------
if not exist "%DATA_DIR%\session-token" (
  "%VPY%" -m telebotdrive token >nul 2>nul
)
if not exist "%DATA_DIR%\session-token" (
  echo [FIX] No session token. Run:  %VPY% -m telebotdrive token
  exit /b 1
)
set /p TBDTOKEN=<"%DATA_DIR%\session-token"

rem --- 4/5 mount -------------------------------------------------------------------
rem already mounted on the drive recorded by the last successful start?
if exist "%DATA_DIR%\last-drive.txt" (
  set /p DRIVE=<"%DATA_DIR%\last-drive.txt"
  if exist "!DRIVE!\" (
    echo TeleBotDrive drive !DRIVE! is already mounted.
    goto mount_done
  )
)
rem pick the default drive letter, then the first free one
set "DRIVE="
for %%L in (T U V W X Y Z) do (
  if not defined DRIVE if not exist "%%L:\" set "DRIVE=%%L:"
)
if not defined DRIVE (
  echo [FIX] No free drive letter found.
  exit /b 1
)
if exist "%DRIVE%\" (
  echo TeleBotDrive drive %DRIVE% is already mounted.
  goto mount_done
)

rem extra outer quotes: cmd /f strips the first and last quote of the
rem command string, so '"%RCLONE%" obscure "%TBDTOKEN%"' would lose them
rem and rclone obscure would never run (empty saved password -> 401)
for /f "delims=" %%i in ('""%RCLONE%" obscure "%TBDTOKEN%""') do set "OBSCURED=%%i"
"%RCLONE%" config create telebotdrive webdav url "http://%HOST_%:%PORT%/dav" vendor other user telebotdrive pass "%OBSCURED%" >nul
if errorlevel 1 (
  echo [FIX] rclone config create failed.
  exit /b 1
)
echo Mounting drive %DRIVE% via rclone (hidden, log: !LOGDIR!\rclone.log) ...
powershell -NoProfile -Command "Start-Process -WindowStyle Hidden -FilePath '%RCLONE%' -ArgumentList 'mount','telebotdrive:','%DRIVE%','--vfs-cache-mode','writes','--dir-cache-time','5s','--log-file','!LOGDIR!\rclone.log','--log-level','INFO'"

set /a TRIES=0
:wait_mount
if exist "%DRIVE%\" goto mounted
set /a TRIES+=1
if !TRIES! geq 30 (
  echo [FIX] Drive %DRIVE% was not mounted within ~30 s.
  echo       See the rclone log: !LOGDIR!\rclone.log
  exit /b 1
)
ping -n 2 127.0.0.1 >nul
goto wait_mount

:mounted
> "!LOGDIR!\last-drive.txt" echo %DRIVE%

:mount_done
rem --- 5/5 verify -------------------------------------------------------------------
set "TESTFILE=%DRIVE%\_tbd_mount_test.tmp"
> "!TESTFILE!" echo tbd
type "!TESTFILE!" | findstr /c:"tbd" >nul && (
  del "!TESTFILE!" >nul 2>nul
  echo TeleDrive is ready on %DRIVE%.
  echo Stop it with: scripts\stop-teledrive.bat
  exit /b 0
)
del "!TESTFILE!" >nul 2>nul
echo [FIX] Drive %DRIVE% did not pass the write/read test.
echo       See: !LOGDIR!\rclone.log
exit /b 1
