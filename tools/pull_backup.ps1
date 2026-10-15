# Copies the newest desk database backup from the server to this PC, so a copy lives off the server.
# Registered as the daily task "DeskBackupPull". Keeps the last 30 copies.
$ErrorActionPreference = "Stop"
$dest = Join-Path $env:USERPROFILE "Backups\desk"
New-Item -ItemType Directory -Force $dest | Out-Null
$file = Join-Path $dest ("desk-" + (Get-Date -Format "yyyy-MM-dd") + ".sqlite.gz")
& scp -q -o BatchMode=yes "hetzner-sa:/var/backups/desk/latest.sqlite.gz" $file
if ($LASTEXITCODE -ne 0) { throw "scp failed with exit code $LASTEXITCODE" }
Get-ChildItem $dest -Filter "desk-*.sqlite.gz" | Sort-Object Name -Descending | Select-Object -Skip 30 | Remove-Item
