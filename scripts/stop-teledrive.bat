@echo off
rem TeleBotDrive - stop the drive mount and the server (Windows).
rem Stops ONLY the rclone process mounting the telebotdrive remote and the
rem 'telebotdrive serve' process - never unrelated python/rclone tasks.

setlocal EnableExtensions EnableDelayedExpansion
title Stop TeleDrive

set "SCRIPT_DIR=%~dp0"
for %%i in ("%SCRIPT_DIR%..") do set "ROOT=%%~fi"

echo Stopping the TeleBotDrive mount(s) ...
rem stop ALL rclone processes that mount the telebotdrive remote - a drive
rem letter filter would leave a second mounted letter running
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='rclone.exe'\" | Where-Object { $_.CommandLine -and $_.CommandLine -like '*mount telebotdrive*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

echo Stopping the TeleBotDrive server ...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine -like '*telebotdrive*serve*' -and ($_.Name -eq 'python.exe' -or $_.Name -eq 'pythonw.exe' -or $_.Name -eq 'telebotdrive.exe') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

ping -n 3 127.0.0.1 >nul

powershell -NoProfile -Command "if (Get-CimInstance Win32_Process -Filter \"Name='rclone.exe'\" | Where-Object { $_.CommandLine -and $_.CommandLine -like '*mount telebotdrive*' }) { exit 0 } else { exit 1 }" >nul 2>nul
if not errorlevel 1 (
  echo Note: a TeleBotDrive mount is still attached - it can take a moment
  echo       to detach. Run this script again if needed.
) else (
  echo All TeleBotDrive mounts stopped.
)
echo TeleBotDrive stopped.
endlocal
exit /b 0
