# Receipt print helper. Runs on the Windows PC connected to the receipt printer
# and prints jobs sent by the receipt page in this PC's browser.
param(
    [int]$Port = 17658
)

$ErrorActionPreference = 'Stop'
$Home_ = Split-Path -Parent $MyInvocation.MyCommand.Path
$ConfigPath = Join-Path $Home_ 'config.json'
$LogPath = Join-Path $Home_ 'agent.log'

function Write-AgentLog($msg) {
    try {
        if ((Test-Path $LogPath) -and (Get-Item $LogPath).Length -gt 512KB) { Remove-Item $LogPath -Force }
        Add-Content -Path $LogPath -Value "$(Get-Date -Format s)  $msg"
    } catch { }
}

$mutex = New-Object System.Threading.Mutex($false, "Local\ReceiptPrintAgent$Port")
if (-not $mutex.WaitOne(0)) { exit 0 }

$config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
$allowedOrigins = @($config.origins | ForEach-Object { ([string]$_).TrimEnd('/').ToLowerInvariant() })

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class ReceiptSpooler {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public class DOCINFO { public string pDocName; public string pOutputFile; public string pDataType; }
    [DllImport("winspool.drv", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool OpenPrinter(string name, out IntPtr h, IntPtr d);
    [DllImport("winspool.drv", SetLastError = true)] static extern bool ClosePrinter(IntPtr h);
    [DllImport("winspool.drv", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern int StartDocPrinter(IntPtr h, int level, [In] DOCINFO di);
    [DllImport("winspool.drv", SetLastError = true)] static extern bool EndDocPrinter(IntPtr h);
    [DllImport("winspool.drv", SetLastError = true)] static extern bool StartPagePrinter(IntPtr h);
    [DllImport("winspool.drv", SetLastError = true)] static extern bool EndPagePrinter(IntPtr h);
    [DllImport("winspool.drv", SetLastError = true)]
    static extern bool WritePrinter(IntPtr h, byte[] buf, int count, out int written);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr CreateFile(string name, uint access, uint share, IntPtr sa, uint disp, uint flags, IntPtr t);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool WriteFile(IntPtr h, byte[] buf, int count, out int written, IntPtr o);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool CloseHandle(IntPtr h);

    public static void ToQueue(string name, byte[] data) {
        IntPtr h;
        if (!OpenPrinter(name, out h, IntPtr.Zero)) throw new Exception("Could not open printer " + name);
        try {
            var di = new DOCINFO { pDocName = "Receipt", pDataType = "RAW" };
            if (StartDocPrinter(h, 1, di) == 0) throw new Exception("Could not start print job on " + name);
            StartPagePrinter(h);
            int written;
            bool ok = WritePrinter(h, data, data.Length, out written);
            EndPagePrinter(h);
            EndDocPrinter(h);
            if (!ok || written != data.Length) throw new Exception("Could not send receipt to " + name);
        } finally { ClosePrinter(h); }
    }

    static IntPtr OpenUsb(string path) {
        IntPtr h = CreateFile(path, 0x40000000, 3, IntPtr.Zero, 3, 0, IntPtr.Zero);
        return h == new IntPtr(-1) ? IntPtr.Zero : h;
    }

    public static bool UsbPresent(string path) {
        IntPtr h = OpenUsb(path);
        if (h == IntPtr.Zero) return false;
        CloseHandle(h);
        return true;
    }

    public static void ToUsb(string path, byte[] data) {
        IntPtr h = OpenUsb(path);
        if (h == IntPtr.Zero) throw new Exception("The USB receipt printer is not connected.");
        try {
            for (int i = 0; i < data.Length; i += 4096) {
                int n = Math.Min(4096, data.Length - i);
                var chunk = new byte[n];
                Array.Copy(data, i, chunk, 0, n);
                int written;
                if (!WriteFile(h, chunk, n, out written, IntPtr.Zero) || written != n)
                    throw new Exception("Could not send receipt to the USB printer.");
            }
        } finally { CloseHandle(h); }
    }
}
"@

$ThermalPattern = '(pos[\s_-]?\d|pos[\s_-]?printer|receipt|thermal|xp[\s_-]?n?\d{2}|xprinter|tm[\s_-]?[tmu]\d|rp[\s_-]?\d{2,3}|zj[\s_-]?\d{2}|zjiang|gprinter|rongta|bixolon|srp[\s_-]?\d|tsp\d|munbyn|hprt|58\s?mm|80\s?mm)'

function Find-ReceiptPrinter([string]$Configured) {
    $printers = @(Get-CimInstance Win32_Printer | ForEach-Object {
        [pscustomobject]@{
            Name = $_.Name
            Port = [string]$_.PortName
            Default = [bool]$_.Default
            Online = -not $_.WorkOffline -and $_.PrinterStatus -ne 7
            Thermal = ("$($_.Name) $($_.DriverName)" -match $ThermalPattern)
            Usb = $null
        }
    })

    $preferred = if ($config.printer) { [string]$config.printer } else { $Configured }
    if ($preferred) {
        $chosen = $printers | Where-Object { $_.Name -ieq $preferred } | Select-Object -First 1
        if ($chosen -and $chosen.Online -and ($chosen.Thermal -or $config.printer)) { return $chosen }
    }
    $hit = $printers | Where-Object { $_.Default -and $_.Thermal -and $_.Online } | Select-Object -First 1
    if ($hit) { return $hit }
    $hit = $printers | Where-Object { $_.Thermal -and $_.Online } | Select-Object -First 1
    if ($hit) { return $hit }

    if (-not ($printers | Where-Object { $_.Thermal })) { return $null }
    $used = @{}
    foreach ($p in $printers) { foreach ($port in $p.Port.Split(',')) { $used[$port.Trim().ToUpperInvariant()] = $true } }

    $generic = @{}
    $usbPrint = 'HKLM:\SYSTEM\CurrentControlSet\Enum\USBPRINT'
    if (Test-Path $usbPrint) {
        foreach ($model in Get-ChildItem $usbPrint) {
            if ($model.PSChildName -ine 'UnknownPrinter' -and $model.PSChildName -notmatch $ThermalPattern) { continue }
            foreach ($inst in Get-ChildItem $model.PSPath) {
                $port = ($inst.PSChildName -split '&')[-1].ToUpperInvariant()
                $generic[$port] = $true
            }
        }
    }
    $found = @()
    $portsKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\Print\Monitors\USB Monitor\Ports'
    if (Test-Path $portsKey) {
        foreach ($key in Get-ChildItem $portsKey) {
            $port = $key.PSChildName.ToUpperInvariant()
            if ($used.ContainsKey($port) -or -not $generic.ContainsKey($port)) { continue }
            $path = (Get-ItemProperty $key.PSPath).'Device Path'
            if ($path -and [ReceiptSpooler]::UsbPresent($path)) {
                $found += [pscustomobject]@{ Name = "USB printer ($port)"; Port = $port; Usb = $path }
            }
        }
    }
    if ($found.Count -eq 1) { return $found[0] }
    return $null
}

function Send-Json($ctx, [int]$status, $obj, [string]$origin) {
    $res = $ctx.Response
    $res.StatusCode = $status
    if ($origin) {
        $res.Headers['Access-Control-Allow-Origin'] = $origin
        $res.Headers['Vary'] = 'Origin'
        $res.Headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        $res.Headers['Access-Control-Allow-Headers'] = 'Content-Type'
        $res.Headers['Access-Control-Allow-Private-Network'] = 'true'
    }
    $bytes = [Text.Encoding]::UTF8.GetBytes(($obj | ConvertTo-Json -Compress))
    $res.ContentType = 'application/json'
    $res.ContentLength64 = $bytes.Length
    $res.OutputStream.Write($bytes, 0, $bytes.Length)
    $res.Close()
}

$listener = New-Object System.Net.HttpListener
$listener.Prefixes.Add("http://127.0.0.1:$Port/")
$listener.Start()
Write-AgentLog "Listening on 127.0.0.1:$Port for $($allowedOrigins -join ', ')"

while ($listener.IsListening) {
    $ctx = $listener.GetContext()
    $origin = ''
    try {
        $req = $ctx.Request
        $reqOrigin = [string]$req.Headers['Origin']
        if (-not $reqOrigin -or ($allowedOrigins -notcontains $reqOrigin.TrimEnd('/').ToLowerInvariant())) {
            Send-Json $ctx 403 @{ ok = $false; error = 'Origin not allowed.' } ''
            continue
        }
        $origin = $reqOrigin
        if ($req.HttpMethod -eq 'OPTIONS') { Send-Json $ctx 200 @{ ok = $true } $origin; continue }

        $path = $req.Url.AbsolutePath
        if ($path -eq '/status' -and $req.HttpMethod -eq 'GET') {
            $printer = Find-ReceiptPrinter ([string]$req.QueryString['printer'])
            Send-Json $ctx 200 @{ ok = $true; agent = 'receipt-print-agent'; printer = $(if ($printer) { $printer.Name } else { $null }) } $origin
            continue
        }
        if ($path -eq '/print' -and $req.HttpMethod -eq 'POST') {
            if ($req.ContentLength64 -gt 20MB) { Send-Json $ctx 413 @{ ok = $false; error = 'Job too large.' } $origin; continue }
            $reader = New-Object IO.StreamReader($req.InputStream, [Text.Encoding]::UTF8)
            $body = $reader.ReadToEnd() | ConvertFrom-Json
            $data = [Convert]::FromBase64String([string]$body.job)
            if ($data.Length -lt 2 -or $data[0] -ne 0x1B -or $data[1] -ne 0x40) {
                Send-Json $ctx 400 @{ ok = $false; error = 'Invalid receipt job.' } $origin
                continue
            }
            $printer = Find-ReceiptPrinter ([string]$body.printer)
            if (-not $printer) { Send-Json $ctx 404 @{ ok = $false; error = 'No connected receipt printer was found.' } $origin; continue }
            if ($printer.Usb) { [ReceiptSpooler]::ToUsb($printer.Usb, $data) } else { [ReceiptSpooler]::ToQueue($printer.Name, $data) }
            Write-AgentLog "Printed receipt on $($printer.Name)"
            Send-Json $ctx 200 @{ ok = $true; printer = $printer.Name } $origin
            continue
        }
        Send-Json $ctx 404 @{ ok = $false; error = 'Not found.' } $origin
    } catch {
        Write-AgentLog "Error: $($_.Exception.Message)"
        try { Send-Json $ctx 500 @{ ok = $false; error = $_.Exception.Message } $origin } catch { }
    }
}
