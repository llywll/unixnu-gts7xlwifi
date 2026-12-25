# migrate-wsl.ps1 - Move the registered WSL2 Ubuntu distribution off C: to a larger disk.
# Safe by design: backs up ext4.vhdx first, never unregisters or deletes the old distro.
# Run this from YOUR OWN Windows terminal. The AI session cannot call wsl.exe.
#
#   powershell -ExecutionPolicy Bypass -File .\scripts\migrate-wsl.ps1
#   powershell -ExecutionPolicy Bypass -File .\scripts\migrate-wsl.ps1 -TargetDir D:\WSL\Ubuntu
#
param(
  [string] $Distro    = 'Ubuntu',
  [string] $TargetDir = 'E:\WSL\Ubuntu',
  [string] $BackupDir = 'E:\WSL\backup'
)

$ErrorActionPreference = 'Stop'

function Info($m) { Write-Host "[info] $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "[warn] $m" -ForegroundColor Yellow }
function Die($m)  { throw $m }

$lxss = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
$entry = Get-ChildItem $lxss -ErrorAction SilentlyContinue |
         Where-Object { (Get-ItemProperty $_.PSPath).DistributionName -eq $Distro } |
         Select-Object -First 1
if (-not $entry) { Die "Distribution '$Distro' is not registered under HKCU\...\Lxss" }

$props = Get-ItemProperty $entry.PSPath
if ($props.Version -ne 2) { Die "Only WSL2 distributions can be moved; Version=$($props.Version)" }

$base = $props.BasePath
$vhdx = Join-Path $base 'ext4.vhdx'
if (-not (Test-Path -LiteralPath $vhdx)) { Die "Cannot find $vhdx" }

$vhdxSize = (Get-Item -LiteralPath $vhdx).Length
$sizeGiB = [math]::Round($vhdxSize / 1GB, 2)
$drive = (Split-Path -Qualifier $TargetDir).TrimEnd(':')
$psDrive = Get-PSDrive -Name $drive -ErrorAction SilentlyContinue
if (-not $psDrive) { Die "Cannot resolve drive $drive" }
$free = [double]$psDrive.Free
$need = [double]($vhdxSize * 2.5)
if ($free -lt $need) {
  Die "Not enough free space on ${drive}: need about $([math]::Round($need/1GB,1)) GiB"
}

if (Test-Path -LiteralPath $TargetDir) {
  if ((Get-ChildItem -LiteralPath $TargetDir -Force | Measure-Object).Count -gt 0) {
    Die "Target directory '$TargetDir' is not empty. Pick an empty path."
  }
}

Write-Host ''
Write-Host '=== WSL migration plan ===' -ForegroundColor White
Write-Host "  Distro       : $Distro (WSL$($props.Version), GUID $($entry.PSChildName))"
Write-Host "  Current vhdx : $vhdx ($sizeGiB GiB)"
Write-Host "  Backup       : $BackupDir\ext4.vhdx.before-move (byte copy, kept)"
Write-Host "  Move to      : $TargetDir"
Write-Host "  Free on ${drive}: $([math]::Round($free/1GB,1)) GiB"
Write-Host ''
Write-Host 'WARNING: this MOVES the virtual disk; all WSL instances will be shut down.' -ForegroundColor Yellow
Write-Host '         Save any work inside WSL before continuing.' -ForegroundColor Yellow
Write-Host '         The script does NOT unregister or delete the old distro.' -ForegroundColor Yellow
Write-Host ''
$answer = Read-Host 'Type YES to continue'
if ($answer -ne 'YES') { Warn 'Aborted by user; nothing was changed.'; return }

Info 'Stopping all WSL instances (wsl --shutdown)'
& wsl.exe --shutdown
if ($LASTEXITCODE -ne 0) { Die "wsl --shutdown failed (exit $LASTEXITCODE)" }

New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null

$backup = Join-Path $BackupDir 'ext4.vhdx.before-move'
Info "Backing up vhdx -> $backup"
Copy-Item -LiteralPath $vhdx -Destination $backup -Force
$h1 = (Get-FileHash -LiteralPath $vhdx -Algorithm SHA256).Hash
$h2 = (Get-FileHash -LiteralPath $backup -Algorithm SHA256).Hash
if ($h1 -ne $h2) { Die 'Backup hash mismatch; aborting before the move' }
Info "Backup verified (SHA256 $($h1.Substring(0,16))...)"

Info "Moving distribution: wsl --manage $Distro --move $TargetDir"
& wsl.exe --manage $Distro --move $TargetDir
if ($LASTEXITCODE -ne 0) {
  Warn "wsl --manage --move failed (exit $LASTEXITCODE)."
  Warn "Nothing was deleted. Your backup is at: $backup"
  Warn 'Use the export/import fallback in docs/wsl-migration.md instead.'
  return
}

Info 'Verifying'
& wsl.exe -l -v
& wsl.exe -d $Distro -e sh -c 'echo user=$(whoami); uname -r; df -h / | tail -1'
Write-Host ''
Info 'Done. Old C: vhdx was MOVED (not deleted); a byte-identical backup remains.'
Info 'Next: cp -a the two repos into ~/ (native ext4), then run scripts/linux/setup-toolchain.py.'
