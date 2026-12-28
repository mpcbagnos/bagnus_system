# Start Expo Go against Metro on this PC. The app talks to Django directly.
# No Tailscale Funnel, mux, or packager proxy.
$ErrorActionPreference = 'Continue'
$MobileRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
$RepoRoot = Resolve-Path (Join-Path $MobileRoot '..')
Set-Location $MobileRoot

$ApiPort = 8082
$MetroPort = 8083
$env:NODE_OPTIONS = '--max-old-space-size=4096'
Remove-Item Env:EXPO_PACKAGER_PROXY_URL -ErrorAction SilentlyContinue
Remove-Item Env:REACT_NATIVE_PACKAGER_HOSTNAME -ErrorAction SilentlyContinue

function Get-LanIPv4 {
    $addrs = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object {
            $_.IPAddress -notlike '127.*' -and
            $_.IPAddress -notlike '169.254.*' -and
            $_.IPAddress -notlike '100.*' -and
            $_.PrefixOrigin -ne 'WellKnown'
        } |
        Sort-Object -Property InterfaceMetric, PrefixLength
    foreach ($a in $addrs) {
        if ($a.IPAddress) { return $a.IPAddress }
    }
    return $null
}

function Get-TailscaleIPv4 {
    $ts = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.InterfaceAlias -match 'Tailscale' -and $_.IPAddress -like '100.*' } |
        Select-Object -First 1
    if ($ts) { return $ts.IPAddress }
    return $null
}

function Ensure-FirewallPort([int]$Port, [string]$Name) {
    $existing = netsh advfirewall firewall show rule name="$Name" 2>$null
    if ($existing -match [regex]::Escape($Name)) { return }
    netsh advfirewall firewall add rule name="$Name" dir=in action=allow protocol=TCP localport=$Port | Out-Null
}

function Set-DirectApiUrl([string]$Url) {
    $configJs = Join-Path $MobileRoot 'config.js'
    $appConfigJs = Join-Path $MobileRoot 'app.config.js'
    if (Test-Path $configJs) {
        $text = [IO.File]::ReadAllText($configJs)
        $updated = [regex]::Replace($text, "const\s+LOCAL_IP\s*=\s*['""][^'""]*['""]", "const LOCAL_IP = '$Url'")
        $updated = [regex]::Replace($updated, "const\s+PRODUCTION_URL\s*=\s*['""][^'""]*['""]", "const PRODUCTION_URL = '$Url'")
        if ($updated -ne $text) {
            [IO.File]::WriteAllText($configJs, $updated, (New-Object Text.UTF8Encoding $false))
        }
    }
    if (Test-Path $appConfigJs) {
        $appText = [IO.File]::ReadAllText($appConfigJs)
        $appUpdated = [regex]::Replace($appText, "apiBaseUrl\s*:\s*['""][^'""]*['""]", "apiBaseUrl: `"$Url`"")
        if ($appUpdated -ne $appText) {
            [IO.File]::WriteAllText($appConfigJs, $appUpdated, (New-Object Text.UTF8Encoding $false))
        }
    }
}

$LanIp = Get-LanIPv4
if (-not $LanIp) { throw 'No LAN IPv4 address found. Connect Ethernet/Wi-Fi and retry.' }
$TailscaleIp = Get-TailscaleIPv4
$ApiUrl = "http://${LanIp}:$ApiPort"

$env:REACT_NATIVE_PACKAGER_HOSTNAME = $LanIp

Ensure-FirewallPort $ApiPort 'BAGNOS Django 8082'
Ensure-FirewallPort $MetroPort 'BAGNOS Expo Metro 8083'
Set-DirectApiUrl $ApiUrl

Write-Host ''
Write-Host "Direct API:  $ApiUrl" -ForegroundColor Green
Write-Host "Expo Go LAN: exp://${LanIp}:$MetroPort" -ForegroundColor Cyan
if ($TailscaleIp) {
    Write-Host "Expo Go Tailscale (Tailscale app on the phone): exp://${TailscaleIp}:$MetroPort" -ForegroundColor Cyan
    Write-Host "API over Tailscale: http://${TailscaleIp}:$ApiPort" -ForegroundColor DarkGray
}
Write-Host 'Phone and this PC must reach each other (same LAN, or Tailscale). Funnel proxy is not used.' -ForegroundColor DarkGray
Write-Host ''

foreach ($port in $MetroPort, 8084) {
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

$apiUp = $false
try {
    $health = Invoke-WebRequest -UseBasicParsing -TimeoutSec 4 "http://127.0.0.1:$ApiPort/health/"
    $apiUp = ($health.StatusCode -eq 200)
} catch { }
if (-not $apiUp) {
    Write-Host "Django is not reachable on port $ApiPort. Start it with:" -ForegroundColor Yellow
    Write-Host "  powershell -ExecutionPolicy Bypass -File `"$RepoRoot\selfhost\windows\start-server.ps1`"" -ForegroundColor Yellow
}

node (Join-Path $PSScriptRoot 'patch-expo-anonymous.js')

function Ensure-ReactNativeDevTools {
    $prepareJs = Join-Path $PSScriptRoot 'prepare-devtools.js'
    node $prepareJs | Out-Null
    if ($LASTEXITCODE -eq 0) { return }

    Write-Host 'Prefetching React Native DevTools (Windows curl is too old for DotSlash)...' -ForegroundColor Yellow
    $dotslashFile = Join-Path $MobileRoot 'node_modules\@react-native\debugger-shell\bin\react-native-devtools'
    if (-not (Test-Path $dotslashFile)) { return }
    $raw = Get-Content -LiteralPath $dotslashFile -Raw
    $jsonStart = $raw.IndexOf('{')
    if ($jsonStart -lt 0) { return }
    $meta = ($raw.Substring($jsonStart) | ConvertFrom-Json).platforms.'windows-x86_64'
    if (-not $meta) { return }

    $archive = Join-Path $env:TEMP 'React.Native.DevTools-windows-x86_64.tar.gz'
    $url = $meta.providers[0].url
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash.ToLower()
    if ($hash -ne $meta.digest) {
        Write-Host "DevTools download hash mismatch ($hash)" -ForegroundColor Yellow
        return
    }

    $ds = Join-Path $MobileRoot 'node_modules\fb-dotslash\bin\windows\dotslash.exe'
    $cacheRoot = & $ds -- cache-dir
    $lockRoot = Join-Path $cacheRoot 'locks\d9'
    if (-not (Test-Path $lockRoot)) {
        & $ds -- fetch $dotslashFile | Out-Null
    }
    $lock = Get-ChildItem -LiteralPath $lockRoot -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $lock) { return }
    $cacheDir = Join-Path $cacheRoot ("d9\" + $lock.Name)
    New-Item -ItemType Directory -Force $cacheDir | Out-Null
    tar.exe -xf $archive -C $cacheDir
    node $prepareJs | Out-Null
}

Ensure-ReactNativeDevTools

$expoArgs = @('expo', 'start', '--lan', '--port', "$MetroPort") + $args
& npx @expoArgs
exit $LASTEXITCODE
