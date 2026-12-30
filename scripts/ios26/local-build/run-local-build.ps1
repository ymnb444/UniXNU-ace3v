param(
    [switch]$InstallWsl,   # First time only: installs WSL2 + Ubuntu-24.04 (requires admin, may ask for reboot)
    [switch]$AutoBoot,     # Boot the resulting image with fastboot automatically after repack
    [string[]]$ExtraRepackArgs = @()
)

$ErrorActionPreference = 'Stop'
$scriptWin = 'C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\ios26-tools\local-build\local-incremental-build.sh'

# Check if a WSL distro is already registered by looking for ext4.vhdx or via wsl -l -q (outside sandbox).
$distros = @(& wsl.exe -l -q 2>$null | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if ($distros.Count -eq 0) {
    if (-not $InstallWsl) {
        Write-Host "No WSL distro found. Run this once in an elevated PowerShell window:" -ForegroundColor Yellow
        Write-Host "  powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -InstallWsl"
        exit 1
    }
    Write-Host "Installing WSL2 + Ubuntu-24.04..."
    & wsl.exe --install -d Ubuntu-24.04 --no-launch
    Write-Host "WSL installation triggered. If Windows asks to restart, restart first, then re-run without -InstallWsl." -ForegroundColor Cyan
    exit 0
}

$distro = $distros[0]
Write-Host "Using WSL distro: $distro" -ForegroundColor Green

$envPrefix = if ($AutoBoot) { "export AUTO_BOOT=1; " } else { "" }
$extra = ($ExtraRepackArgs | ForEach-Object { "'" + $_ + "'" }) -join ' '
$cmd = "$envPrefix bash '$scriptWin' $extra"

& wsl.exe -d $distro -u root bash -lc $cmd
exit $LASTEXITCODE
