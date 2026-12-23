@echo off
rem TeleBotDrive - stop the drive mount and the server (Windows).
rem Stops ONLY the rclone process mounting the telebotdrive remote and the
rem 'telebotdrive serve' process - never unrelated python/rclone tasks.

setlocal EnableExtensions EnableDelayedExpansion
title Stop TeleDrive

set "SCRIPT_DIR=%~dp0"
for %%i in ("%SCRIPT_DIR%..") do set "ROOT=%%~fi"

set "DATA_DIR=%USERPROFILE%\.telebotdrive"
if exist "%ROOT%\.env" (
  for /f "usebackq tokens=1,* delims==" %%a in ("%ROOT%\.env") do (
    if /i "%%a"=="TELEBOTDRIVE_DATA_DIR" set "DATA_DIR=%%~b"
  )
)
echo !DATA_DIR! | findstr /r /b /c:"[A-Za-z]:" >nul || set "DATA_DIR=%USERPROFILE%\.telebotdrive"

set "DRIVE=T:"
if exist "!DATA_DIR!\last-drive.txt" (
  set /p DRIVE=<"!DATA_DIR!\last-drive.txt"
)

echo Stopping the TeleBotDrive mount on %DRIVE% ...
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='rclone.exe'\" | Where-Object { $_.CommandLine -and $_.CommandLine -like '*mount telebotdrive*' -and $_.CommandLine -like '*%DRIVE%*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

echo Stopping the TeleBotDrive server ...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine -like '*telebotdrive*serve*' -and ($_.Name -eq 'python.exe' -or $_.Name -eq 'pythonw.exe' -or $_.Name -eq 'telebotdrive.exe') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

ping -n 3 127.0.0.1 >nul

if exist "%DRIVE%\" (
  echo Note: drive %DRIVE% is still visible - it may take a moment to detach.
) else (
  echo Drive %DRIVE% unmounted.
)
echo TeleBotDrive stopped.
endlocal
exit /b 0
