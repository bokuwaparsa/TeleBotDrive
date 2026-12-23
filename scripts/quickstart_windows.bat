@echo off
rem TeleBotDrive - one-command quick start for Windows.
rem Sets up Python venv + dependencies, creates .env, asks for the bot
rem token, checks the installation, then starts the server and mounts the
rem drive (rclone + WinFsp). Safe to run more than once.
rem
rem Usage:
rem   scripts\quickstart_windows.bat

setlocal EnableExtensions EnableDelayedExpansion
title TeleBotDrive - quick start

set "SCRIPT_DIR=%~dp0"
for %%i in ("%SCRIPT_DIR%..") do set "ROOT=%%~fi"
cd /d "%ROOT%"

set "DATA_DIR=%USERPROFILE%\.telebotdrive"
if exist "%ROOT%\.env" (
  for /f "usebackq tokens=1,* delims==" %%a in ("%ROOT%\.env") do (
    if /i "%%a"=="TELEBOTDRIVE_DATA_DIR" set "DATA_DIR=%%~b"
  )
)

echo ============================================================
echo  TeleBotDrive quick start ^(Windows^)
echo  repo: %ROOT%
echo ============================================================

rem --- 1/7 Python 3.9+ --------------------------------------------------------
set "PYCMD="
py -3 -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul && set "PYCMD=py -3"
if not defined PYCMD (
  python -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul && set "PYCMD=python"
)
if not defined PYCMD (
  echo [FIX] Python 3.9+ was not found on this machine.
  echo        Install it with:   winget install Python.Python.3.12
  echo        ^(or download from https://www.python.org/downloads/^)
  echo        Then run this script again.
  pause
  exit /b 1
)
echo [1/7] Python found: %PYCMD%

rem --- 2/7 venv + dependencies -------------------------------------------------
if not exist ".venv\Scripts\python.exe" (
  echo [2/7] Creating virtual environment .venv ...
  %PYCMD% -m venv .venv
  if errorlevel 1 (
    echo [FIX] Could not create .venv.
    pause
    exit /b 1
  )
)
set "VPY=%ROOT%\.venv\Scripts\python.exe"
echo [2/7] Installing dependencies ^(this can take a minute^) ...
"%VPY%" -m pip install --upgrade pip --quiet
"%VPY%" -m pip install -r requirements.txt -e . --quiet
if errorlevel 1 (
  echo [FIX] Dependency installation failed - check your internet connection.
  pause
  exit /b 1
)

rem --- 3/7 .env + bot token ----------------------------------------------------
if not exist ".env" (
  copy /y ".env.example" ".env" >nul
  echo [3/7] Created .env from .env.example
) else (
  echo [3/7] Using existing .env
)
set "TOKEN_PLACEHOLDER="
set "TOKEN_MISSING="
for /f "usebackq tokens=1,* delims==" %%a in ("%ROOT%\.env") do (
  if /i "%%a"=="TELEGRAM_BOT_TOKEN" (
    set "TOKVAL=%%~b"
    if "!TOKVAL!"=="" (set "TOKEN_MISSING=1")
    echo !TOKVAL! | findstr /b /c:"123456789:AAxxx" >nul && set "TOKEN_PLACEHOLDER=1"
  )
)
if defined TOKEN_MISSING (
  echo TELEGRAM_BOT_TOKEN= >>"%ROOT%\.env"
  set "TOKEN_PLACEHOLDER=1"
)
if defined TOKEN_PLACEHOLDER (
  echo.
  echo       Get a bot token from @BotFather in Telegram: /newbot
  set /p TOKEN_IN="       Bot token> "
  set "CHK=!TOKEN_IN!"
  if "!CHK!"=="" ( echo [FIX] No token entered. & pause & exit /b 1 )
  if "!CHK::=!"=="!CHK!" (
    echo [FIX] That does not look like a bot token ^(it must contain ':'^).
    pause
    exit /b 1
  )
  powershell -NoProfile -Command "(Get-Content '%ROOT%\.env') -replace '^TELEGRAM_BOT_TOKEN=.*','TELEGRAM_BOT_TOKEN=!TOKEN_IN!' ^| Set-Content '%ROOT%\.env' -Encoding ASCII"
  echo       Token saved into .env ^(gitignored - never commit it^).
)

rem --- 4/7 doctor ---------------------------------------------------------------
echo.
echo [4/7] Diagnosing the installation ...
rem The doctor exit code is intentionally NOT checked here: a fresh machine
rem legitimately reports rclone/WinFsp as missing - start-teledrive.bat
rem (step 5) installs them on demand or prints exact install commands.
"%VPY%" -m telebotdrive doctor
echo        ^(missing rclone/WinFsp above is fine - step 5 handles it^)
echo.

rem --- 5/7 start + mount --------------------------------------------------------
echo [5/7] Starting the server and mounting the drive ...
call "%SCRIPT_DIR%start-teledrive.bat"
if errorlevel 1 (
  echo [FIX] start-teledrive.bat reported a problem - see the messages above.
  pause
  exit /b 1
)

rem --- 6/7 check channel binding ------------------------------------------------
set "CHKOUT=%TEMP%\tbd-check-%RANDOM%.txt"
"%VPY%" -m telebotdrive check > "%CHKOUT%" 2>&1
if errorlevel 1 (
  echo.
  echo [FIX] "telebotdrive check" failed - output:
  type "%CHKOUT%"
  del "%CHKOUT%" >nul 2>nul
  pause
  exit /b 1
)
set "NO_CHANNEL="
findstr /i /c:"channel: not set" "%CHKOUT%" >nul && set "NO_CHANNEL=1"
del "%CHKOUT%" >nul 2>nul
if defined NO_CHANNEL (
  echo.
  echo [6/7] Storage channel: not bound yet.
  echo        1. Create a PRIVATE channel in Telegram ^(e.g. "My Drive"^).
  echo        2. Add this bot as an ADMINISTRATOR with post/edit/delete/pin rights.
  echo        3. Forward any message from that channel to the bot, or send /bind.
  echo        The server and the drive are already running - after /bind,
  echo        files you copy to the drive are stored automatically.
) else (
  echo [6/7] Storage channel OK.
)

rem --- 7/7 summary ---------------------------------------------------------------
echo.
echo [7/7] Done.
echo        Start again later : scripts\start-teledrive.bat
echo        Stop              : scripts\stop-teledrive.bat
echo        Auto-start login  : scripts\install-autostart.bat
choice /c YN /n /m "       Install auto-start at login now? [Y/N] "
if not errorlevel 2 call "%SCRIPT_DIR%install-autostart.bat"
echo.
endlocal
