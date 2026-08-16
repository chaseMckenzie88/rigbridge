# Installs the RigBridge add-on into Blender and registers the MCP server
# with Claude Code.
#
#   powershell -ExecutionPolicy Bypass -File install.ps1
#   powershell -ExecutionPolicy Bypass -File install.ps1 -BlenderVersion 4.1
#
# With no -BlenderVersion it installs into every Blender config version it
# finds, so the add-on is there whichever one you open.
#
# Re-run after editing anything under addon\. Blender has to be restarted (or
# the add-on toggled off and on) to pick the changes up.

param(
    [string]$BlenderVersion = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$configRoot = Join-Path $env:APPDATA "Blender Foundation\Blender"

if (-not (Test-Path $configRoot)) {
    Write-Error "No Blender config folder at $configRoot. Run Blender once first."
}

if ($BlenderVersion) {
    $versions = @($BlenderVersion)
} else {
    $versions = Get-ChildItem $configRoot -Directory | Select-Object -ExpandProperty Name
}
if (-not $versions) {
    Write-Error "No Blender versions found under $configRoot."
}

$source = Join-Path $root "addon\rigbridge"
Write-Host "Installing add-on..." -ForegroundColor Cyan
foreach ($v in $versions) {
    $addonsDir = Join-Path $configRoot "$v\scripts\addons"
    New-Item -ItemType Directory -Force -Path $addonsDir | Out-Null
    $target = Join-Path $addonsDir "rigbridge"
    if (Test-Path $target) {
        Remove-Item -Recurse -Force $target
    }
    Copy-Item -Recurse $source $target
    # Stale bytecode from a previous version otherwise shadows the new files.
    Get-ChildItem -Path $target -Filter "__pycache__" -Recurse -Directory -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "  Blender $v  ->  $target" -ForegroundColor Green
}

Write-Host "`nRegistering MCP server with Claude Code..." -ForegroundColor Cyan
$python = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $python) {
    Write-Warning "python is not on PATH. Install Python 3.8+ and re-run, or register manually."
} else {
    # register_mcp.py edits ~/.claude.json directly; the `claude` CLI is not
    # always on PATH, especially in a non-interactive shell.
    & $python.Source (Join-Path $root "register_mcp.py")
}

Write-Host @"

Done. To finish:
  1. Start Blender with start.cmd (it enables the add-on and starts listening).
     Or open Blender yourself, enable 'RigBridge' in Preferences > Add-ons,
     then press N in the viewport and click Start in the RigBridge tab.
  2. In Claude Code, run /mcp to confirm 'rigbridge' is connected.
"@ -ForegroundColor Cyan
