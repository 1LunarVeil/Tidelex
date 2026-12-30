# Create a desktop shortcut pointing to the installed Tidelex.exe
# Usage (from repo/install dir):
#   powershell -ExecutionPolicy Bypass -File scripts\create_shortcut.ps1
# Optional: -TargetExe <path to Tidelex.exe> -Name <shortcut name>
param(
  [string]$TargetExe = "",
  [string]$Name = "Tidelex"
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($TargetExe)) {
  $root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
  $candidates = @(
    (Join-Path $env:LOCALAPPDATA "Programs\Tidelex\Tidelex.exe"),
    (Join-Path $root "dist\Tidelex\Tidelex.exe"),
    (Join-Path $root "Tidelex\Tidelex.exe"),
    (Join-Path $root "Tidelex.exe")
  )
  foreach ($c in $candidates) {
    if (Test-Path -LiteralPath $c) { $TargetExe = $c; break }
  }
}

if ([string]::IsNullOrWhiteSpace($TargetExe) -or -not (Test-Path -LiteralPath $TargetExe)) {
  Write-Error "Tidelex.exe not found. Build it first (scripts\build_desktop.py) or pass -TargetExe."
  exit 1
}

$exe = (Resolve-Path -LiteralPath $TargetExe).Path
$workDir = Split-Path -Parent $exe
$desktop = [Environment]::GetFolderPath("Desktop")
$lnkPath = Join-Path $desktop ($Name + ".lnk")

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($lnkPath)
$shortcut.TargetPath = $exe
$shortcut.WorkingDirectory = $workDir
$shortcut.Description = "Tidelex English Learning Station"
$shortcut.IconLocation = "$exe,0"
$shortcut.Save()

Write-Output "Shortcut created: $lnkPath"
Write-Output "Target: $exe"
