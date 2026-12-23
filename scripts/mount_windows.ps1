<#
.SYNOPSIS
  TeleBotDrive mount helper for Windows (rewritten, .env aware).

.DESCRIPTION
  Mounts the TeleBotDrive WebDAV endpoint as a Windows drive letter.

  Method "rclone" (default, recommended) uses rclone + WinFsp: works on any
  port, streams well, supports large chunked files. Method "netuse" uses
  the built-in WebDAV redirector (WebClient) - it is EXPERIMENTAL: it needs
  port 80/443, BasicAuthLevel=2 and writes go through ranged PUTs. Prefer
  rclone.

  Settings resolution (highest wins):
    parameters  >  TELEBOTDRIVE_WEBDAV_TOKEN env  >  <repo>\.env
                >  %USERPROFILE%\.telebotdrive\session-token
  Host/port/token are read from <repo>\.env automatically; nothing about
  this machine is hardcoded and the token is never printed.

.EXAMPLE
  .\mount_windows.ps1                          # rclone mount, drive T:
  .\mount_windows.ps1 -DriveLetter X:
  .\mount_windows.ps1 -Method netuse -Port 80  # experimental redirector
  .\mount_windows.ps1 -Unmount
#>
param(
    [string]$DriveLetter = "T:",
    [string]$Url = "",
    [int]$Port = -1,
    [string]$WebDavHost = "127.0.0.1",
    [string]$Token = "",
    [ValidateSet("rclone", "netuse")]
    [string]$Method = "rclone",
    [switch]$Unmount,
    [switch]$Persistent,
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = "Stop"
$DataDir = Join-Path $env:USERPROFILE ".telebotdrive"
$RcloneLog = Join-Path $DataDir "rclone.log"
$script:HadError = $false

function Write-Info($msg)  { Write-Host $msg }
function Write-Warn2($msg) { Write-Host $msg -ForegroundColor Yellow }
function Write-Err2($msg)  { Write-Host $msg -ForegroundColor Red; $script:HadError = $true }

# --- .env helpers -----------------------------------------------------------
function Get-EnvValue {
    param([string]$Key, [string[]]$Paths)
    foreach ($p in $Paths) {
        if (Test-Path $p) {
            $line = Get-Content $p | Where-Object { $_ -match "^\s*$Key\s*=" } | Select-Object -First 1
            if ($line) {
                $val = ($line -split "=", 2)[1].Trim().Trim('"').Trim("'")
                if ($val) { return $val }
            }
        }
    }
    return $null
}

$envCandidates = @(
    (Join-Path $RepoRoot ".env"),
    (Join-Path $DataDir ".env")
)

# --- resolve host / port / token ---------------------------------------------
if ($Port -lt 0) {
    $envPort = Get-EnvValue -Key "TELEBOTDRIVE_WEBDAV_PORT" -Paths $envCandidates
    if ($envPort) { $Port = [int]$envPort } else { $Port = 8764 }
}
$envHost = Get-EnvValue -Key "TELEBOTDRIVE_WEBDAV_HOST" -Paths $envCandidates
if ($envHost) { $WebDavHost = $envHost }

if (-not $Url) { $Url = "http://${WebDavHost}:${Port}/dav" }

function Resolve-Token {
    if ($Token) { return $Token }
    if ($env:TELEBOTDRIVE_WEBDAV_TOKEN) { return $env:TELEBOTDRIVE_WEBDAV_TOKEN }
    $fromEnv = Get-EnvValue -Key "TELEBOTDRIVE_WEBDAV_TOKEN" -Paths $envCandidates
    if ($fromEnv) { return $fromEnv }
    $tokPath = Join-Path $DataDir "session-token"
    if (Test-Path $tokPath) {
        $t = (Get-Content $tokPath -Raw).Trim()
        if ($t) { return $t }
    }
    return $null
}

# --- wait for the WebDAV port ------------------------------------------------
function Wait-WebDavPort {
    param([int]$Seconds = 60)
    Write-Info "Waiting for the TeleBotDrive server at ${WebDavHost}:${Port} ..."
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $tcp = New-Object Net.Sockets.TcpClient
            $tcp.Connect($WebDavHost, $Port)
            $tcp.Close()
            return $true
        } catch { Start-Sleep -Seconds 1 }
    }
    return $false
}

# --- unmount -----------------------------------------------------------------
if ($Unmount) {
    Write-Info "Unmounting TeleBotDrive ($DriveLetter) ..."
    # net use mapping only if one actually exists for this letter
    $netUseList = cmd /c "net use 2>nul" | Out-String
    if ($netUseList -match [regex]::Escape($DriveLetter)) {
        & net use $DriveLetter /delete /y 2>$null | Out-Null
        Write-Info "  removed net use mapping $DriveLetter"
    }
    # stop only the rclone process mounting THIS remote + drive
    $procs = Get-CimInstance Win32_Process -Filter "Name='rclone.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -and
            $_.CommandLine -like "*mount telebotdrive*" -and
            $_.CommandLine -like "*$DriveLetter*"
        }
    foreach ($p in $procs) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Info "  stopped rclone process $($p.ProcessId)"
    }
    if (-not $procs -and ($netUseList -notmatch [regex]::Escape($DriveLetter))) {
        Write-Warn2 "  nothing was mounted on $DriveLetter"
    }
    Write-Info "Done."
    exit 0
}

# --- mount --------------------------------------------------------------------
$token = Resolve-Token
if (-not $token) {
    Write-Err2 "ERROR: no WebDAV session token found."
    Write-Err2 "Pass -Token <value>, set TELEBOTDRIVE_WEBDAV_TOKEN, or run 'telebotdrive token' first."
    exit 1
}

if ($Method -eq "rclone") {
    $rcloneCmd = Get-Command rclone -ErrorAction SilentlyContinue
    if (-not $rcloneCmd) {
        Write-Warn2 "rclone not found - trying winget (a window/UAC may appear) ..."
        cmd /c "winget install --id Rclone.Rclone -e --accept-source-agreements --accept-package-agreements 2>nul"
        $rcloneCmd = Get-Command rclone -ErrorAction SilentlyContinue
    }
    if (-not $rcloneCmd) {
        Write-Err2 "ERROR: rclone is not installed."
        Write-Err2 "Install it with: winget install Rclone.Rclone  (or scoop install rclone)"
        Write-Err2 "Download page: https://rclone.org/install/"
        exit 1
    }
    $rclone = $rcloneCmd.Source

    $winfspOk = $false
    foreach ($var in @("ProgramFiles", "ProgramFiles(x86)")) {
        $base = [Environment]::GetEnvironmentVariable($var)
        if ($base -and (Test-Path (Join-Path $base "WinFsp"))) { $winfspOk = $true; break }
    }
    if (-not $winfspOk) {
        Write-Warn2 "WinFsp not found - trying winget (this needs one UAC prompt) ..."
        cmd /c "winget install --id WinFsp.WinFsp -e --accept-source-agreements --accept-package-agreements 2>nul"
        foreach ($var in @("ProgramFiles", "ProgramFiles(x86)")) {
            $base = [Environment]::GetEnvironmentVariable($var)
            if ($base -and (Test-Path (Join-Path $base "WinFsp"))) { $winfspOk = $true; break }
        }
    }
    if (-not $winfspOk) {
        Write-Err2 "ERROR: WinFsp is not installed (rclone needs it to mount drive letters)."
        Write-Err2 "Install it with: winget install WinFsp.WinFsp  - https://winfsp.dev/rel/"
        exit 1
    }

    if (-not (Wait-WebDavPort)) {
        Write-Err2 "ERROR: the TeleBotDrive server is not reachable on ${WebDavHost}:${Port}."
        Write-Err2 "Start it first:  telebotdrive serve   (log: $DataDir\debug.log)"
        exit 1
    }

    # pick a free drive letter if the requested one is taken
    if (Test-Path "$DriveLetter\") {
        Write-Info "Drive $DriveLetter already exists - looking for a free letter ..."
        $used = @((Get-PSDrive -PSProvider FileSystem | ForEach-Object { $_.Name + ":" }))
        $picked = $null
        foreach ($letter in @("T:", "U:", "V:", "W:", "X:", "Y:", "Z:", "S:", "R:", "Q:")) {
            if ($used -notcontains $letter) { $picked = $letter; break }
        }
        if (-not $picked) {
            Write-Err2 "ERROR: no free drive letter found."
            exit 1
        }
        $DriveLetter = $picked
    }

    Write-Info "Creating/updating rclone remote 'telebotdrive' -> $Url (token is not printed) ..."
    $obscured = & $rclone obscure $token
    if ($LASTEXITCODE -ne 0) {
        Write-Err2 "ERROR: 'rclone obscure' failed."
        exit 1
    }
    & $rclone config create telebotdrive webdav url $url vendor other `
        user telebotdrive pass $obscured | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Err2 "ERROR: 'rclone config create' failed (exit $LASTEXITCODE)."
        exit 1
    }

    Write-Info "Mounting $DriveLetter (rclone + WinFsp, hidden, log: $RcloneLog) ..."
    $mountArgs = @('mount', 'telebotdrive:', "$DriveLetter",
        '--vfs-cache-mode', 'writes', '--dir-cache-time', '5s',
        '--log-file', $RcloneLog, '--log-level', 'INFO')
    Start-Process -WindowStyle Hidden -FilePath $rclone -ArgumentList $mountArgs

    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline -and -not (Test-Path "$DriveLetter\")) {
        Start-Sleep -Milliseconds 500
    }
    if (Test-Path "$DriveLetter\") {
        Write-Info ""
        Write-Info "TeleDrive is ready on $DriveLetter  ($Url via rclone)"
        Write-Info "Stop it with:  .\mount_windows.ps1 -Unmount"
        exit 0
    }
    Write-Err2 "ERROR: drive $DriveLetter did not appear within 15 s."
    Write-Err2 "See the rclone log: $RcloneLog  (and $DataDir\debug.log)"
    exit 1
}

# --- experimental: built-in WebDAV redirector ---------------------------------
Write-Warn2 "NOTE: the built-in Windows WebDAV redirector (net use) is EXPERIMENTAL."
Write-Warn2 "It requires port 80 or 443, BasicAuthLevel=2, and writes go through"
Write-Warn2 "ranged PUTs (slower). rclone + WinFsp is the recommended method."

if ($Port -ne 80 -and $Port -ne 443) {
    Write-Warn2 "The redirector only supports ports 80/443 - current port is $Port."
    Write-Warn2 "Start the server with:  telebotdrive serve --port 80"
    $Port = 80
    $Url = "http://${WebDavHost}:80/dav"
}

$webclient = Get-Service WebClient -ErrorAction SilentlyContinue
if ($webclient) {
    if ($webclient.StartType -eq "Disabled") { Set-Service WebClient -StartupType Manual }
    if ($webclient.Status -ne "Running") { Start-Service WebClient }
} else {
    Write-Warn2 "WebClient service not found on this Windows edition."
}

$basicAuth = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Services\WebClient\Parameters" `
    -ErrorAction SilentlyContinue).BasicAuthLevel
if ($null -ne $basicAuth -and $basicAuth -lt 2) {
    Write-Warn2 "WebClient BasicAuthLevel is $basicAuth (1 = HTTPS only)."
    Write-Warn2 "As admin, run:  Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\WebClient\Parameters' -Name BasicAuthLevel -Value 2; Restart-Service WebClient"
    Write-Warn2 "Continuing anyway - authentication may fail."
}

if (-not (Wait-WebDavPort)) {
    Write-Err2 "ERROR: the TeleBotDrive server is not reachable on ${WebDavHost}:${Port}."
    Write-Err2 "Start it first:  telebotdrive serve --port 80   (log: $DataDir\debug.log)"
    exit 1
}

Write-Info "Mounting $DriveLetter -> $Url"
$persistArg = if ($Persistent) { "/persistent:yes" } else { "/persistent:no" }
& net use $DriveLetter $url /user:telebotdrive $token $persistArg
if ($LASTEXITCODE -ne 0) {
    Write-Err2 "ERROR: net use failed (exit $LASTEXITCODE)."
    Write-Err2 "Common causes: port (use 80), BasicAuthLevel (see above), server not running."
    Write-Err2 "Recommended: install rclone + WinFsp and run .\mount_windows.ps1 (rclone is the default)."
    exit $LASTEXITCODE
}
Write-Info "Mounted. Open '$DriveLetter' in Explorer (experimental path)."
