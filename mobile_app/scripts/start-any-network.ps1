# Start Expo Go on any network through the BAGNOS Tailscale Funnel URL.
# Website/API stay on https://win-qlhqc77q5oc.taildf4074.ts.net
# Expo Go opens the same host; Funnel mux sends Metro traffic to port 8083.
$ErrorActionPreference = 'Continue'
$MobileRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
$RepoRoot = Resolve-Path (Join-Path $MobileRoot '..')
Set-Location $MobileRoot

$PublicUrl = 'https://win-qlhqc77q5oc.taildf4074.ts.net'
$MuxPort = 8091
$env:NODE_OPTIONS = '--max-old-space-size=4096'
$env:EXPO_PACKAGER_PROXY_URL = $PublicUrl
$env:REACT_NATIVE_PACKAGER_HOSTNAME = 'win-qlhqc77q5oc.taildf4074.ts.net'

Write-Host ''
Write-Host "Expo Go + API: $PublicUrl" -ForegroundColor Green
Write-Host 'Open Expo Go on any network and enter:' -ForegroundColor Green
Write-Host "  exps://win-qlhqc77q5oc.taildf4074.ts.net" -ForegroundColor Cyan
Write-Host 'Metro port 8083 (BAGNOS uses 8082, Funnel mux uses 8091).' -ForegroundColor DarkGray
Write-Host ''

foreach ($port in 8083, 8084) {
    Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object {
            $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)" -ErrorAction SilentlyContinue
            if ($proc -and $proc.CommandLine -match 'expo|metro|cli\\start') {
                Write-Host "Stopping leftover Expo on port $port (PID $($_.OwningProcess))" -ForegroundColor Yellow
                Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue
            }
        }
}
Start-Sleep -Seconds 1

$muxUp = Get-NetTCPConnection -LocalPort $MuxPort -State Listen -ErrorAction SilentlyContinue
if (-not $muxUp) {
    Write-Host "Starting Funnel mux on port $MuxPort" -ForegroundColor Yellow
    Start-Process -FilePath 'powershell.exe' -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',
        '-File', (Join-Path $RepoRoot 'selfhost\windows\start-funnel-mux.ps1')
    ) -WindowStyle Hidden | Out-Null
    Start-Sleep -Seconds 2
}

$ts = Get-Command tailscale -ErrorAction SilentlyContinue
if (-not $ts) {
    $tsPath = 'C:\Program Files\Tailscale\tailscale.exe'
    if (Test-Path $tsPath) { $ts = Get-Item $tsPath }
}
if ($ts) {
    $tsExe = if ($ts.Source) { $ts.Source } else { $ts.FullName }
    & $tsExe funnel --bg --https=443 $MuxPort | Out-Host
}

node (Join-Path $PSScriptRoot 'patch-expo-anonymous.js')

$prepareJs = Join-Path $PSScriptRoot 'prepare-devtools.js'
if (Test-Path $prepareJs) {
    node $prepareJs | Out-Null
}

$expoArgs = @('expo', 'start', '--localhost', '--port', '8083') + $args
& npx @expoArgs
exit $LASTEXITCODE
