# Sets up the Open Cloud credentials that publish_animation needs.
#
# Run this in your OWN terminal window, not through Claude -- the whole point is
# that the key goes from your clipboard into the file without passing through a
# chat transcript or a command line that gets logged.
#
#   powershell -ExecutionPolicy Bypass -File setup_publish.ps1
#
# The key is read with Read-Host -AsSecureString, so it is not echoed as you
# paste it and does not land in your PowerShell history.

$ErrorActionPreference = "Stop"

$dir  = Join-Path $env:USERPROFILE ".rigbridge"
$path = Join-Path $dir "publish.json"

Write-Host ""
Write-Host "RigBridge -- Open Cloud publishing setup" -ForegroundColor Cyan
Write-Host ""
Write-Host "Get a key from create.roblox.com -> Settings -> Open Cloud API Keys."
Write-Host "It needs the 'asset:write' permission, and its owner must match the"
Write-Host "user or group you enter below."
Write-Host ""

if (Test-Path $path) {
    Write-Host "$path already exists." -ForegroundColor Yellow
    $overwrite = Read-Host "Overwrite it? (y/N)"
    if ($overwrite -ne "y") {
        Write-Host "Left alone. Nothing changed."
        exit 0
    }
}

# The owner id is asked for first on purpose: it is the part that can fail
# validation, and failing after the key has been pasted means pasting it again.
Write-Host "Who owns the published animations?"
Write-Host "  1) my Roblox account"
Write-Host "  2) a group"
$choice = Read-Host "Choose (1/2)"

if ($choice -eq "2") {
    $ownerKey = "groupId"
    $ownerId  = Read-Host "Group id"
} else {
    $ownerKey = "userId"
    $ownerId  = Read-Host "Your Roblox user id (the number in your profile URL)"
}

if ($ownerId -notmatch '^\d+$') {
    Write-Host "That is not a numeric id. Nothing written." -ForegroundColor Red
    exit 1
}

# Roblox ids passed Int32 years ago -- 2489862379 does not fit in [int].
$ownerIdValue = 0L
if (-not [System.Int64]::TryParse($ownerId, [ref]$ownerIdValue)) {
    Write-Host "That id is too large to be a Roblox id. Nothing written." -ForegroundColor Red
    exit 1
}

Write-Host ""
$secure = Read-Host "Paste your Open Cloud API key (hidden)" -AsSecureString
$bstr   = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $apiKey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}

if ([string]::IsNullOrWhiteSpace($apiKey)) {
    Write-Host "No key entered. Nothing written." -ForegroundColor Red
    exit 1
}

if (-not (Test-Path $dir)) {
    New-Item -ItemType Directory -Path $dir | Out-Null
}

$config = [ordered]@{ apiKey = $apiKey }
$config[$ownerKey] = $ownerIdValue
# Not Out-File -Encoding utf8: Windows PowerShell 5.1 prepends a BOM, which
# trips up strict JSON readers. WriteAllText with UTF8Encoding($false) does not.
$json = $config | ConvertTo-Json
[System.IO.File]::WriteAllText($path, $json, (New-Object System.Text.UTF8Encoding($false)))

# Strip inherited permissions so only this account can read the key.
icacls $path /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null

$apiKey = $null
[System.GC]::Collect()

Write-Host ""
Write-Host "Wrote $path" -ForegroundColor Green
Write-Host "Locked to your account only. This file is outside the repo on purpose."
Write-Host ""
Write-Host "Now tell Claude to dry-run a publish -- it will confirm the key loads"
Write-Host "and that Roblox accepts it, without creating any assets."
Write-Host ""
