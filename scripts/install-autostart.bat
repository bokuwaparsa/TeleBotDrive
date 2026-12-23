@echo off
rem TeleBotDrive - optional auto-start at login (Windows).
rem
rem   install-autostart.bat              add a Startup shortcut that runs
rem                                      start-teledrive.bat at login
rem   install-autostart.bat --uninstall  remove the shortcut
rem   install-autostart.bat --status     show whether auto-start is installed

setlocal EnableExtensions
set "SCRIPT_DIR=%~dp0"
for %%i in ("%SCRIPT_DIR%..") do set "ROOT=%%~fi"
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "LNK=%STARTUP%\TeleBotDrive.lnk"

if /i "%~1"=="--status" (
  if exist "%LNK%" (
    echo Auto-start is INSTALLED: %LNK%
  ) else (
    echo Auto-start is not installed.
  )
  exit /b 0
)

if /i "%~1"=="--uninstall" (
  if exist "%LNK%" (
    del "%LNK%"
    echo Auto-start removed ^(deleted %LNK%^).
  ) else (
    echo Auto-start was not installed.
  )
  exit /b 0
)

if not exist "%SCRIPT_DIR%start-teledrive.bat" (
  echo [FIX] start-teledrive.bat not found next to this script.
  exit /b 1
)
powershell -NoProfile -Command "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut('%LNK%'); $s.TargetPath = '%SCRIPT_DIR%start-teledrive.bat'; $s.WorkingDirectory = '%ROOT%'; $s.Description = 'Start TeleBotDrive server + drive'; $s.Save()"
if errorlevel 1 (
  echo [FIX] Could not create the shortcut.
  exit /b 1
)
echo Auto-start installed: TeleBotDrive will start at login.
echo Remove it with:  scripts\install-autostart.bat --uninstall
echo NOTE: if you use TELEBOTDRIVE_PROXY, the VPN must be running before
echo login start - the start script waits for the proxy for up to 90 s.
endlocal
exit /b 0
