# One-click CI probe build + local repack + fastboot boot for Ace 3V iOS 26.5.2.
# Double-click build-and-deploy.bat, or run in an interactive PowerShell window:
#   powershell -ExecutionPolicy Bypass -File build-and-deploy.ps1 [-FullBuild] [-SkipPush] [-NoAutoBoot]
param(
    [switch]$FullBuild,      # default is fast_probe=true (skip LTO ref rebuild and auto-inventory)
    [switch]$SkipPush,       # skip git push (assumes commits are already on GitHub main)
    [switch]$NoAutoBoot,     # stop after producing boot image instead of fastboot boot
    [string]$BaseImg = "C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\assets\ios26\boot_ace3v_ios26_split63.img",
    [string]$OutDir = "",
    [string[]]$ExtraBootArgs = @()  # extra KEY=VAL arguments passed to repack_boot.py --arg
)
$ErrorActionPreference = "Stop"
Write-Host "=== build-and-deploy v3 (PortableGit auto-PATH + system proxy) ===" -ForegroundColor Cyan
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# Git may only exist inside WorkBuddy's bundled PortableGit (not on system PATH).
# Add BOTH cmd\ and mingw64\bin\ (remote-https and git-credential-manager live in mingw64\bin).
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    $pgCmdCandidates = @()
    foreach ($root in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA)) {
        if ($root) { $pgCmdCandidates += (Join-Path $root "Git\cmd") }
    }
    $wbPg = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "Programs\WorkBuddy\versions\*\resources\vendor\PortableGit\cmd") -Directory -ErrorAction SilentlyContinue |
        Sort-Object { $_.FullName } -Descending | ForEach-Object { $_.FullName }
    $pgCmdCandidates += $wbPg
    foreach ($cmdDir in $pgCmdCandidates) {
        if (Test-Path (Join-Path $cmdDir "git.exe")) {
            $mingwBin = Join-Path (Split-Path -Parent $cmdDir) "mingw64\bin"
            $env:Path = "$cmdDir;$mingwBin;$env:Path"
            Write-Host "Using Git from: $cmdDir" -ForegroundColor DarkGray
            break
        }
    }
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw "git.exe not found on PATH or in bundled PortableGit. Install Git for Windows or run from Git Bash."
}

# Inherit Windows system proxy (git/curl ignore registry ProxyServer and time out on github.com:443 without it).
if (-not $env:HTTPS_PROXY -and -not $env:https_proxy) {
    try {
        $inet = Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings" -ErrorAction Stop
        if ($inet.ProxyEnable -eq 1 -and $inet.ProxyServer) {
            $ps = [string]$inet.ProxyServer
            # Handle "http=host:port;https=host:port" or bare "host:port"
            if ($ps -match "https=([^;]+)") { $proxyAddr = $Matches[1] }
            elseif ($ps -match "http=([^;]+)") { $proxyAddr = $Matches[1] }
            else { $proxyAddr = $ps }
            if ($proxyAddr -notmatch "^https?://") { $proxyAddr = "http://$proxyAddr" }
            $env:HTTP_PROXY = $proxyAddr
            $env:HTTPS_PROXY = $proxyAddr
            $env:http_proxy = $proxyAddr
            $env:https_proxy = $proxyAddr
            if (-not $env:NO_PROXY) { $env:NO_PROXY = "127.0.0.1,localhost,::1" }
            $env:GIT_CONFIG_COUNT = "1"
            $env:GIT_CONFIG_KEY_0 = "http.proxy"
            $env:GIT_CONFIG_VALUE_0 = $proxyAddr
            Write-Host "Using system proxy for git/curl/GCM: $proxyAddr" -ForegroundColor DarkGray
        }
    } catch {
        Write-Host "Could not read system proxy settings: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DeviceRepo = (Resolve-Path (Join-Path $ScriptDir "..\..")).Path
$Workspace = Split-Path -Parent $DeviceRepo
$CiRepo = Join-Path $Workspace "UniXNU-ci"
if (-not (Test-Path $CiRepo)) { throw "UniXNU-ci repo not found next to UniXNU-ace3v: $CiRepo" }
if (-not $OutDir) { $OutDir = Join-Path $Workspace "ios26-tools\out" }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$Fastboot = "C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\assets\tools\pt34\platform-tools\fastboot.exe"
if (-not (Test-Path $Fastboot)) { throw "pt34 fastboot.exe not found at $Fastboot" }
$Repack = Join-Path $ScriptDir "repack_boot.py"

function Invoke-GitPush([string]$RepoPath) {
    Push-Location $RepoPath
    try {
        $branch = (& git branch --show-current).Trim()
        if (-not $branch) { throw "Detached HEAD in $RepoPath" }
        Write-Host "==> git push origin $branch ($RepoPath)" -ForegroundColor Cyan
        & git push origin "HEAD:$branch"
        if ($LASTEXITCODE -ne 0) { throw "git push failed in $RepoPath (exit $LASTEXITCODE)" }
        $sha = (& git rev-parse HEAD).Trim()
        return $sha
    } finally { Pop-Location }
}

if (-not $SkipPush) {
    $devSha = Invoke-GitPush $DeviceRepo
    $ciSha = Invoke-GitPush $CiRepo
} else {
    $devSha = (& git -C $DeviceRepo rev-parse origin/main).Trim()
    $ciSha = (& git -C $CiRepo rev-parse origin/main).Trim()
}
Write-Host "Device commit: $devSha" -ForegroundColor Green
Write-Host "CI commit    : $ciSha" -ForegroundColor Green

# Obtain token in memory only via GCM (interactive login already completed by git push above).
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$credLines = "protocol=https`nhost=github.com`n`n" | & git credential fill 2>$null
$ErrorActionPreference = $prevEap
$token = ""
foreach ($ln in $credLines) { if ($ln -like "password=*") { $token = $ln.Substring(9) } }
if (-not $token) {
    throw "Could not obtain GitHub token from git credential manager. Sign in once via 'git push' in a normal terminal first."
}
$headers = @{ Authorization = "Bearer $token"; Accept = "application/vnd.github+json"; "X-GitHub-Api-Version" = "2022-11-28" }
$repoApi = "https://api.github.com/repos/ymnb444/UniXNU-ci"

# Trigger workflow_dispatch.
$fastProbe = -not [bool]$FullBuild
$dispatchTime = [DateTime]::UtcNow.AddSeconds(-10)
$body = @{ ref = "main"; inputs = @{ fast_probe = $fastProbe } } | ConvertTo-Json -Depth 6
Write-Host "==> Dispatching ace3v-kernel-ios26.yml (fast_probe=$fastProbe)" -ForegroundColor Cyan
Invoke-RestMethod -Method Post -Uri "$repoApi/actions/workflows/ace3v-kernel-ios26.yml/dispatches" -Headers $headers -Body $body -ContentType "application/json" | Out-Null

# Find the queued run for our CI head_sha.
$run = $null
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Seconds 5
    $runs = Invoke-RestMethod -Method Get -Uri "$repoApi/actions/workflows/ace3v-kernel-ios26.yml/runs?event=workflow_dispatch&per_page=15" -Headers $headers
    $cand = $runs.workflow_runs | Where-Object { $_.head_sha -eq $ciSha } | Sort-Object created_at -Descending | Select-Object -First 1
    if ($cand) { $run = $cand; break }
}
if (-not $run) { throw "Timed out waiting for dispatched workflow run for commit $ciSha" }
$runId = $run.id
Write-Host "Run URL: $($run.html_url)" -ForegroundColor Cyan

# Poll until complete.
$lastStatus = ""
while ($true) {
    $run = Invoke-RestMethod -Method Get -Uri "$repoApi/actions/runs/$runId" -Headers $headers
    $state = "$($run.status)/$($run.conclusion)"
    if ($state -ne $lastStatus) {
        Write-Host "[$(Get-Date -Format HH:mm:ss)] CI $state  ($($run.run_attempt))" -ForegroundColor Yellow
        $lastStatus = $state
    }
    if ($run.status -eq "completed") { break }
    Start-Sleep -Seconds 20
}

if ($run.conclusion -ne "success") {
    Write-Host "==> CI FAILED ($($run.conclusion)); downloading failed job logs..." -ForegroundColor Red
    $jobs = Invoke-RestMethod -Method Get -Uri "$repoApi/actions/runs/$runId/jobs?per_page=50" -Headers $headers
    foreach ($j in ($jobs.jobs | Where-Object { $_.conclusion -ne "success" })) {
        $failedSteps = ($j.steps | Where-Object { $_.conclusion -eq "failure" } | ForEach-Object { $_.name }) -join ", "
        Write-Host ("  Job #{0}: {1}  failed step(s): {2}" -f $j.id, $j.name, $failedSteps) -ForegroundColor Red
        $logOut = Join-Path $OutDir "ci-failed-job-$($j.id).log"
        try {
            $curl = Join-Path $env:SystemRoot "System32\curl.exe"
            & $curl -sSL --fail -H "Authorization: Bearer $token" -H "Accept: application/vnd.github+json" -o $logOut "$repoApi/actions/jobs/$($j.id)/logs"
            Write-Host "  Saved log: $logOut (tell the assistant to read this file)" -ForegroundColor Yellow
        } catch {
            Write-Host "  Could not download job log automatically: $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
    exit 1
}

# Download artifact zip.
$arts = Invoke-RestMethod -Method Get -Uri "$repoApi/actions/runs/$runId/artifacts" -Headers $headers
$art = $arts.artifacts | Where-Object { $_.name -eq "ace3v-kernel-linux" } | Select-Object -First 1
if (-not $art) { throw "Artifact 'ace3v-kernel-linux' not found in successful run $runId" }
$zipPath = Join-Path $OutDir "ace3v-kernel-linux-$runId.zip"
Write-Host "==> Downloading artifact to $zipPath" -ForegroundColor Cyan
$curl = Join-Path $env:SystemRoot "System32\curl.exe"
& $curl -fL --retry 3 -H "Authorization: Bearer $token" -o $zipPath $art.archive_download_url
if ($LASTEXITCODE -ne 0) { throw "curl failed downloading artifact (exit $LASTEXITCODE)" }
$token = $null

# Repack locally (swaps real seed + aligns kernel Data UUID + verifies HMAC).
$bootImg = Join-Path $OutDir "boot_ace3v_ios26_split65.img"
$repackArgs = @($Repack, "--base", $BaseImg, "--ci-artifact", $zipPath, "--out", $bootImg)
foreach ($ea in $ExtraBootArgs) { $repackArgs += @("--arg", $ea) }
Write-Host "==> Repacking boot image locally" -ForegroundColor Cyan
& python @repackArgs
if ($LASTEXITCODE -ne 0) { throw "repack_boot.py failed (exit $LASTEXITCODE)" }
Write-Host "Boot image ready: $bootImg" -ForegroundColor Green

if ($NoAutoBoot) {
    Write-Host "Skipping fastboot boot (-NoAutoBoot). Manual command:"
    Write-Host "  `"$Fastboot`" boot `"$bootImg`""
    exit 0
}

# Check fastboot visibility.
$fbOut = & $Fastboot devices 2>&1
$firstLine = ($fbOut | Where-Object { $_ -match "\s+fastboot" } | Select-Object -First 1)
if ($firstLine) {
    $serial = ($firstLine -split "\s+")[0]
    Write-Host "==> Device $serial is in fastboot; booting split65 (no partition write)" -ForegroundColor Cyan
    & $Fastboot -s $serial boot $bootImg
    if ($LASTEXITCODE -ne 0) { throw "fastboot boot failed" }
    Write-Host "fastboot boot OK. Watch the bottom-left screen HUD and Apple logo progress." -ForegroundColor Green
} else {
    Write-Host "Phone is NOT in fastboot right now (current list: $fbOut)." -ForegroundColor Yellow
    Write-Host "Reboot into bootloader (hold Power + Vol Down, or from TWRP run 'adb reboot bootloader'), then run:"
    Write-Host "  `"$Fastboot`" -s 24e82a29 boot `"$bootImg`""
}
