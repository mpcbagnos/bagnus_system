# Keeps the Funnel mux alive: public HTTPS -> Django :8082 or Expo Metro :8083
$ErrorActionPreference = 'Continue'
$MuxJs = Join-Path $PSScriptRoot 'funnel-mux.js'
$Node = 'C:\Program Files\nodejs\node.exe'
if (-not (Test-Path -LiteralPath $Node)) {
    $cmd = Get-Command node -ErrorAction SilentlyContinue
    if ($cmd) { $Node = $cmd.Source } else { throw 'node.exe not found' }
}

while ($true) {
    & $Node $MuxJs
    Start-Sleep -Seconds 2
}
