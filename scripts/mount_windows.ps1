<#
.SYNOPSIS
  TeleBotDrive mount helper for Windows.

.DESCRIPTION
  Mounts the TeleBotDrive WebDAV endpoint as a Windows drive letter.

  Method "netuse" uses the built-in Windows WebDAV redirector (WebClient
  service). Method "rclone" uses rclone + WinFsp (recommended: reliable and
  supports large files well). "auto" picks rclone when installed, otherwise
  netuse.

.EXAMPLE
  .\mount_windows.ps1                          # mount T: from defaults
  .\mount_windows.ps1 -DriveLetter X: -Port 80
  .\mount_windows.ps1 -Method rclone
  .\mount_windows.ps1 -Unmount
#>
param(
    [string]$DriveLetter = "T:",
    [string]$Url = "",
    [int]$Port = 8764,
    [string]$Token = "",
    [ValidateSet("auto", "netuse", "rclone")]
    [string]$Method = "auto",
    [string]$MountPoint = "TeleBotDrive",
    [switch]$Unmount,
    [switch]$Persistent
)

$ErrorActionPreference = "Stop"

function Get-SessionToken {
    if ($Token) { return $Token }
    if ($env:TELEBOTDRIVE_WEBDAV_TOKEN) { return $env:TELEBOTDRIVE_WEBDAV_TOKEN }
    $tokPath = Join-Path $env:USERPROFILE ".telebotdrive\session-token"
    if (Test-Path $tokPath) {
        return (Get-Content $tokPath -Raw).Trim()
    }
    Write-Host "ERROR: no token. Pass -Token <value>, set TELEBOTDRIVE_WEBDAV_TOKEN," -ForegroundColor Red
    Write-Host "or run 'telebotdrive token' first." -ForegroundColor Red
    exit 1
}

function Get-WebDavUrl {
    if ($Url) { return $Url }
    return "http://127.0.0.1:$Port/dav"
}

# ---- Unmount ---------------------------------------------------------------
if ($Unmount) {
    Write-Host "Unmounting $DriveLetter ..."
    & net use $DriveLetter /delete /y 2>$null
    Get-Process rclone -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowTitle -like "*$MountPoint*" } |
        Stop-Process -Force -ErrorAction SilentlyContinue
    & taskkill /IM rclone.exe /F 2>$null | Out-Null
    Write-Host "Done."
    exit 0
}

$token = Get-SessionToken
$url = Get-WebDavUrl

# ---- Method selection ------------------------------------------------------
$hasRclone = [bool](Get-Command rclone -ErrorAction SilentlyContinue)
if ($Method -eq "auto") {
    $Method = if ($hasRclone) { "rclone" } else { "netuse" }
}

# ---- net use ---------------------------------------------------------------
if ($Method -eq "netuse") {
    Write-Host "Ensuring WebClient service is running ..."
    $svc = Get-Service WebClient -ErrorAction SilentlyContinue
    if ($svc) {
        if ($svc.StartType -eq "Disabled") {
            Set-Service WebClient -StartupType Manual
        }
        if ($svc.Status -ne "Running") {
            Start-Service WebClient
        }
    }
    Write-Host "Mounting $DriveLetter -> $url"
    $persistArg = if ($Persistent) { "/persistent:yes" } else { "/persistent:no" }
    & net use $DriveLetter $url /user:telebotdrive $token $persistArg
    if ($LASTEXITCODE -ne 0) {
        Write-Host ""
        Write-Host "net use failed (exit $LASTEXITCODE). Common causes:" -ForegroundColor Yellow
        Write-Host "  * Windows' WebDAV redirector supports ports 80/443 only."
        Write-Host "    Try:  .\mount_windows.ps1 -Port 80   (after 'telebotdrive serve --port 80')"
        Write-Host "  * WebClient service disabled (Start-Service WebClient as admin)"
        Write-Host "  * Server not running - start it with:  telebotdrive serve"
        Write-Host "  * Otherwise install WinFsp+rclone and run with -Method rclone"
        exit $LASTEXITCODE
    }
    Write-Host "Mounted. Open '$DriveLetter' in Explorer."
    exit 0
}

# ---- rclone + WinFsp -------------------------------------------------------
if (-not $hasRclone) {
    Write-Host "rclone not found. Install it: winget install Rclone.Rclone" -ForegroundColor Red
    exit 1
}
if (-not (Test-Path "$env:ProgramFiles\WinFsp") -and
        -not (Test-Path "${env:ProgramFiles(x86)}\WinFsp")) {
    Write-Host "WinFsp not found. Install it: winget install WinFsp.WinFsp" -ForegroundColor Red
    exit 1
}
Write-Host "Creating rclone remote 'telebotdrive' -> $url"
& rclone config create telebotdrive webdav url $url vendor other `
    user telebotdrive pass (rclone obscure $token) 2>$null | Out-Null
Write-Host "Mounting $MountPoint ..."
Start-Process -NoNewWindow rclone -ArgumentList @(
    "mount", "telebotdrive:", "$MountPoint",
    "--vfs-cache-mode", "writes", "--dir-cache-time", "5s"
)
Start-Sleep -Seconds 3
Write-Host "Mounted at $MountPoint (Ctrl+C the rclone window or run -Unmount to detach)."
