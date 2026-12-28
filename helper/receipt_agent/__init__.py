"""Downloadable Windows helper that prints receipts on any client PC."""

import base64
import re
from pathlib import Path

AGENT_PORT = 17658
_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9.\-\[\]:]+$")

_INSTALLER = r"""
$ErrorActionPreference = 'Stop'
$origin = '__ORIGIN__'
$port = __PORT__
$dir = Join-Path $env:LOCALAPPDATA 'ReceiptPrintAgent'
New-Item -ItemType Directory -Force $dir | Out-Null
$agent = Join-Path $dir 'agent.ps1'
$configPath = Join-Path $dir 'config.json'

$origins = @($origin)
$printer = ''
if (Test-Path $configPath) {
    try {
        $old = Get-Content $configPath -Raw | ConvertFrom-Json
        $origins = @(@($old.origins) + $origin | Where-Object { $_ } | Select-Object -Unique)
        if ($old.printer) { $printer = [string]$old.printer }
    } catch { }
}
@{ origins = $origins; printer = $printer } | ConvertTo-Json | Set-Content -Path $configPath -Encoding UTF8

Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
    Where-Object { $_.CommandLine -like '*ReceiptPrintAgent\agent.ps1*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 500

[IO.File]::WriteAllBytes($agent, [Convert]::FromBase64String('__AGENT__'))

$arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$agent`" -Port $port"
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Startup')) 'Receipt Print Agent.lnk'))
$link.TargetPath = 'powershell.exe'
$link.Arguments = $arguments
$link.WorkingDirectory = $dir
$link.WindowStyle = 7
$link.Save()

Start-Process powershell.exe -ArgumentList $arguments -WindowStyle Hidden
Start-Sleep -Seconds 3
try {
    $status = Invoke-RestMethod -Uri "http://127.0.0.1:$port/status" -Headers @{ Origin = $origin } -TimeoutSec 10
    if ($status.printer) {
        Write-Host "Receipt printing is ready on this PC. Printer: $($status.printer)" -ForegroundColor Green
    } else {
        Write-Host 'Receipt printing is installed. Connect and turn on the receipt printer.' -ForegroundColor Yellow
    }
} catch {
    Write-Host "The receipt print helper did not start: $($_.Exception.Message)" -ForegroundColor Red
}
"""


def build_installer(origin):
    origin = (origin or "").rstrip("/")
    if not _ORIGIN_RE.match(origin):
        raise ValueError("Invalid site address.")
    agent = (Path(__file__).parent / "agent.ps1").read_bytes()
    script = (
        _INSTALLER.replace("__ORIGIN__", origin)
        .replace("__PORT__", str(AGENT_PORT))
        .replace("__AGENT__", base64.b64encode(agent).decode())
    )
    encoded = base64.b64encode(script.encode("utf-8")).decode()
    chunks = [encoded[i:i + 76] for i in range(0, len(encoded), 76)]
    lines = [
        "@echo off",
        "setlocal",
        "title Receipt printer setup",
        "echo Setting up receipt printing on this PC...",
        'powershell -NoProfile -ExecutionPolicy Bypass -Command "$t = Get-Content -LiteralPath \'%~f0\'; '
        "$s = ($t | Select-Object -Skip ([array]::IndexOf($t, '::PAYLOAD') + 1)) -join ''; "
        'Invoke-Expression ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($s)))"',
        "pause",
        "exit /b",
        "::PAYLOAD",
        *chunks,
    ]
    return "\r\n".join(lines) + "\r\n"
