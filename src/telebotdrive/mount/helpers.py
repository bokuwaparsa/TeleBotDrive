"""Human-readable mounting instructions, shared by the CLI (/token-ish help)
and the docs. The actual helper scripts live in ``scripts/``."""

__all__ = [
    "mount_instructions_windows",
    "mount_instructions_linux",
    "mount_instructions_rclone",
]


def mount_instructions_windows(url: str, token: str, drive: str = "T:") -> str:
    return f"""Windows — mount the drive (choose one):

A) Built-in WebDAV redirector (no extra software):
   1. Start an elevated PowerShell and make sure the WebClient service runs:
        Set-Service WebClient -StartupType Automatic; Start-Service WebClient
   2. Mount:
        net use {drive} {url} /user:telebotdrive {token} /persistent:yes
   (or run scripts\\mount_windows.ps1)

   NOTE: the Windows redirector officially supports ports 80/443; if mounting
   http://127.0.0.1:8764 fails, run TeleBotDrive on port 80
   (telebotdrive serve --port 80) or use option B.

B) rclone + WinFsp (recommended — reliable, streaming, large files):
   1. Install WinFsp (https://winfsp.dev/rel/) and rclone (https://rclone.org).
   2. rclone config → new remote → webdav → url = {url}, vendor = other,
      user = telebotdrive, pass = {token}
   3. Mount:
        rclone mount tbdrive: {drive} --vfs-cache-mode writes
   (scripts\\mount_windows.ps1 -Method rclone does this for you)
"""


def mount_instructions_linux(url: str, token: str,
                             mountpoint: str = "~/TeleBotDrive") -> str:
    return f"""Linux — mount the drive (choose one):

A) davfs2:
   1. sudo apt install davfs2   (or dnf install davfs2)
   2. Add credentials to ~/.davfs2/secrets:
        {url} telebotdrive {token}
   3. Mount:
        mkdir -p {mountpoint}
        sudo mount -t davfs {url} {mountpoint}
   (or simply run scripts/mount_linux.sh)

B) rclone + FUSE (recommended — streaming, chunked files behave better):
   1. Install rclone and fuse3.
   2. rclone config → webdav remote (url {url}, vendor other,
      user telebotdrive, pass {token})
   3. rclone mount tbdrive: {mountpoint} --vfs-cache-mode writes --daemon
"""


def mount_instructions_rclone(url: str, token: str) -> str:
    return f"""rclone (any platform):
    rclone config          # webdav remote: url={url} vendor=other
                           # user=telebotdrive pass={token}
    rclone ls tbdrive:
    rclone mount tbdrive: /mnt/telebotdrive --vfs-cache-mode writes
"""
