"""Print receipt HTML directly to a Windows thermal printer.

Browser printing on long-roll thermal drivers can rescale or shift the page.
This renders the receipt at the printer's exact dot width and sends it as an
ESC/POS raster image, so the output always lines up with the paper.
"""

import base64
import ctypes
import html as html_lib
import http.client
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from ctypes import wintypes
from urllib.parse import urlparse

# (printable dots, layout width in CSS pixels)
PAPER_DOTS = {
    "57mm": (384, 192),
    "58mm": (384, 192),
    "80mm": (576, 288),
}

_THERMAL_NAME = re.compile(
    r"(pos[\s_-]?\d|pos[\s_-]?printer|receipt|thermal|xp[\s_-]?[n]?\d{2}|xprinter|"
    r"tm[\s_-]?[tmu]\d|rp[\s_-]?\d{2,3}|zj[\s_-]?\d{2}|zjiang|gprinter|rongta|"
    r"bixolon|srp[\s_-]?\d|tsp\d|munbyn|hprt|58\s?mm|80\s?mm|58mm|80mm)",
    re.I,
)

_print_lock = threading.Lock()


class ThermalPrintError(Exception):
    pass


# ── Windows spooler ─────────────────────────────────────────────

class _PRINTER_INFO_2(ctypes.Structure):
    _fields_ = [
        ("pServerName", wintypes.LPWSTR),
        ("pPrinterName", wintypes.LPWSTR),
        ("pShareName", wintypes.LPWSTR),
        ("pPortName", wintypes.LPWSTR),
        ("pDriverName", wintypes.LPWSTR),
        ("pComment", wintypes.LPWSTR),
        ("pLocation", wintypes.LPWSTR),
        ("pDevMode", ctypes.c_void_p),
        ("pSepFile", wintypes.LPWSTR),
        ("pPrintProcessor", wintypes.LPWSTR),
        ("pDatatype", wintypes.LPWSTR),
        ("pParameters", wintypes.LPWSTR),
        ("pSecurityDescriptor", ctypes.c_void_p),
        ("Attributes", wintypes.DWORD),
        ("Priority", wintypes.DWORD),
        ("DefaultPriority", wintypes.DWORD),
        ("StartTime", wintypes.DWORD),
        ("UntilTime", wintypes.DWORD),
        ("Status", wintypes.DWORD),
        ("cJobs", wintypes.DWORD),
        ("AveragePPM", wintypes.DWORD),
    ]


class _DOC_INFO_1(ctypes.Structure):
    _fields_ = [
        ("pDocName", wintypes.LPWSTR),
        ("pOutputFile", wintypes.LPWSTR),
        ("pDatatype", wintypes.LPWSTR),
    ]


def _spooler():
    ws = ctypes.WinDLL("winspool.drv", use_last_error=True)
    ws.EnumPrintersW.argtypes = [wintypes.DWORD, wintypes.LPWSTR, wintypes.DWORD,
                                 ctypes.c_void_p, wintypes.DWORD,
                                 ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
    ws.OpenPrinterW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p]
    ws.ClosePrinter.argtypes = [wintypes.HANDLE]
    ws.StartDocPrinterW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p]
    ws.StartDocPrinterW.restype = wintypes.DWORD
    ws.StartPagePrinter.argtypes = [wintypes.HANDLE]
    ws.EndPagePrinter.argtypes = [wintypes.HANDLE]
    ws.EndDocPrinter.argtypes = [wintypes.HANDLE]
    ws.WritePrinter.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                ctypes.POINTER(wintypes.DWORD)]
    ws.GetDefaultPrinterW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    return ws


def list_printers():
    ws = _spooler()
    flags = 0x2 | 0x4  # PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS
    needed, count = wintypes.DWORD(), wintypes.DWORD()
    ws.EnumPrintersW(flags, None, 2, None, 0, ctypes.byref(needed), ctypes.byref(count))
    if not needed.value:
        return []
    buf = ctypes.create_string_buffer(needed.value)
    if not ws.EnumPrintersW(flags, None, 2, buf, needed, ctypes.byref(needed), ctypes.byref(count)):
        return []
    infos = ctypes.cast(buf, ctypes.POINTER(_PRINTER_INFO_2))
    printers = []
    for i in range(count.value):
        info = infos[i]
        offline = bool(info.Attributes & 0x400) or bool(info.Status & 0x80)
        name, driver = info.pPrinterName or "", info.pDriverName or ""
        printers.append({
            "name": name,
            "driver": driver,
            "port": info.pPortName or "",
            "online": not offline,
            "thermal": bool(_THERMAL_NAME.search(f"{name} {driver}")),
        })
    return printers


def _default_printer():
    ws = _spooler()
    size = wintypes.DWORD(0)
    ws.GetDefaultPrinterW(None, ctypes.byref(size))
    if not size.value:
        return ""
    buf = ctypes.create_unicode_buffer(size.value)
    return buf.value if ws.GetDefaultPrinterW(buf, ctypes.byref(size)) else ""


def _send_to_queue(name, payload):
    ws = _spooler()
    handle = wintypes.HANDLE()
    if not ws.OpenPrinterW(name, ctypes.byref(handle), None):
        raise ThermalPrintError(f"Could not open printer {name}.")
    try:
        doc = _DOC_INFO_1("Receipt", None, "RAW")
        if not ws.StartDocPrinterW(handle, 1, ctypes.byref(doc)):
            raise ThermalPrintError(f"Could not start a print job on {name}.")
        try:
            ws.StartPagePrinter(handle)
            written = wintypes.DWORD()
            data = ctypes.create_string_buffer(payload, len(payload))
            ok = ws.WritePrinter(handle, data, len(payload), ctypes.byref(written))
            ws.EndPagePrinter(handle)
            if not ok or written.value != len(payload):
                raise ThermalPrintError(f"Could not send the receipt to {name}.")
        finally:
            ws.EndDocPrinter(handle)
    finally:
        ws.ClosePrinter(handle)


# ── Direct USB (printer plugged into a port with no queue) ──────

def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.CreateFileW.restype = wintypes.HANDLE
    k.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


_INVALID_HANDLE = wintypes.HANDLE(-1).value


def _open_usb(path):
    k = _kernel32()
    handle = k.CreateFileW(path, 0x40000000, 0x3, None, 3, 0, None)
    if not handle or handle == _INVALID_HANDLE:
        return None
    return handle


def _unbound_usb_printers(used_ports):
    import winreg

    base = r"SYSTEM\CurrentControlSet\Control\Print\Monitors\USB Monitor\Ports"
    found = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except OSError:
        return found
    with root:
        index = 0
        while True:
            try:
                port = winreg.EnumKey(root, index)
            except OSError:
                break
            index += 1
            if port.upper() in used_ports:
                continue
            try:
                with winreg.OpenKey(root, port) as key:
                    path = winreg.QueryValueEx(key, "Device Path")[0]
            except OSError:
                continue
            if not _is_generic_usb_printer(port):
                continue
            handle = _open_usb(path)
            if handle:
                _kernel32().CloseHandle(handle)
                found.append({"name": f"USB printer ({port})", "usb_path": path, "port": port})
    return found


def _is_generic_usb_printer(port):
    """Only accept USB printers that Windows could not identify by model."""
    import winreg

    base = r"SYSTEM\CurrentControlSet\Enum\USBPRINT"
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except OSError:
        return False
    with root:
        i = 0
        while True:
            try:
                model = winreg.EnumKey(root, i)
            except OSError:
                return False
            i += 1
            if model.lower() != "unknownprinter" and not _THERMAL_NAME.search(model):
                continue
            try:
                with winreg.OpenKey(root, model) as model_key:
                    j = 0
                    while True:
                        try:
                            instance = winreg.EnumKey(model_key, j)
                        except OSError:
                            break
                        j += 1
                        if instance.upper().endswith("&" + port.upper()):
                            return True
            except OSError:
                continue


def _send_to_usb(path, payload):
    handle = _open_usb(path)
    if not handle:
        raise ThermalPrintError("The USB receipt printer is not connected.")
    k = _kernel32()
    try:
        for start in range(0, len(payload), 4096):
            chunk = payload[start:start + 4096]
            written = wintypes.DWORD()
            buf = ctypes.create_string_buffer(chunk, len(chunk))
            if not k.WriteFile(handle, buf, len(chunk), ctypes.byref(written), None) or written.value != len(chunk):
                raise ThermalPrintError("Could not send the receipt to the USB printer.")
    finally:
        k.CloseHandle(handle)


def find_thermal_printer(configured=""):
    """Return the connected thermal printer to use, or None."""
    if os.name != "nt":
        return None
    printers = list_printers()
    by_name = {p["name"].lower(): p for p in printers}

    configured = (configured or "").strip()
    if configured:
        chosen = by_name.get(configured.lower())
        if chosen and not chosen["thermal"]:
            return None
        if chosen and chosen["online"]:
            return chosen

    default = by_name.get(_default_printer().lower())
    if default and default["thermal"] and default["online"]:
        return default

    online = [p for p in printers if p["thermal"] and p["online"]]
    if online:
        return online[0]

    if any(p["thermal"] for p in printers):
        used = {port.strip().upper() for p in printers for port in p["port"].split(",")}
        usb = _unbound_usb_printers(used)
        if len(usb) == 1:
            return usb[0]
    return None


# ── Headless browser rendering ──────────────────────────────────

def _find_browser():
    override = os.environ.get("RECEIPT_RENDER_BROWSER", "").strip()
    if override and os.path.isfile(override):
        return override
    if os.name == "nt":
        roots = [os.environ.get(k, "") for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        rels = [
            r"Google\Chrome\Application\chrome.exe",
            r"Microsoft\Edge\Application\msedge.exe",
            r"Chromium\Application\chrome.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        ]
        for rel in rels:
            for root in roots:
                path = os.path.join(root, rel) if root else ""
                if path and os.path.isfile(path):
                    return path
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
        path = shutil.which(name)
        if path:
            return path
    for path in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ):
        if os.path.isfile(path):
            return path
    raise ThermalPrintError("Chrome or Edge is required to render receipts.")


class _WebSocket:
    def __init__(self, url, timeout=20):
        parsed = urlparse(url)
        self.sock = socket.create_connection((parsed.hostname, parsed.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET {parsed.path} HTTP/1.1\r\nHost: {parsed.hostname}:{parsed.port}\r\n"
            f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode())
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ThermalPrintError("Renderer connection closed.")
            self.buf += chunk
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ThermalPrintError("Could not connect to the receipt renderer.")

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self.buf)))
            if not chunk:
                raise ThermalPrintError("Renderer connection closed.")
            self.buf += chunk
        data, self.buf = self.buf[:n], self.buf[n:]
        return data

    def send(self, text):
        payload = text.encode()
        header = bytearray([0x81])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = os.urandom(4)
        header += mask
        key = (mask * (n // 4 + 1))[:n]
        masked = (int.from_bytes(payload, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")
        self.sock.sendall(bytes(header) + masked)

    def recv(self):
        message = b""
        while True:
            b0, b1 = self._read(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            data = self._read(n)
            opcode = b0 & 0x0F
            if opcode == 0x8:
                raise ThermalPrintError("Renderer connection closed.")
            if opcode in (0x9, 0xA):
                continue
            message += data
            if b0 & 0x80:
                return message.decode()

    def close(self):
        self.sock.close()


class _CDP:
    def __init__(self, ws, allowed_origin, asset_loader=None):
        self.ws = ws
        self.next_id = 0
        self.allowed_origin = allowed_origin
        self.asset_loader = asset_loader
        self.events = []

    def _send(self, method, params=None):
        self.next_id += 1
        self.ws.send(json.dumps({"id": self.next_id, "method": method, "params": params or {}}))
        return self.next_id

    def _next(self):
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("method") == "Fetch.requestPaused":
                params = msg["params"]
                url = params["request"]["url"]
                parsed = urlparse(url)
                origin = f"{parsed.scheme}://{parsed.netloc}".lower()
                if origin == self.allowed_origin and self.asset_loader:
                    asset = self.asset_loader(parsed.path)
                    if asset:
                        content_type, body = asset
                        self._send("Fetch.fulfillRequest", {
                            "requestId": params["requestId"],
                            "responseCode": 200,
                            "responseHeaders": [{"name": "Content-Type", "value": content_type}],
                            "body": base64.b64encode(body).decode(),
                        })
                    else:
                        self._send("Fetch.failRequest", {"requestId": params["requestId"], "errorReason": "BlockedByClient"})
                elif url.startswith("data:") or origin == self.allowed_origin:
                    self._send("Fetch.continueRequest", {"requestId": params["requestId"]})
                else:
                    self._send("Fetch.failRequest", {"requestId": params["requestId"], "errorReason": "BlockedByClient"})
                continue
            return msg

    def call(self, method, params=None):
        call_id = self._send(method, params)
        while True:
            msg = self._next()
            if msg.get("id") == call_id:
                if "error" in msg:
                    raise ThermalPrintError(msg["error"].get("message", "Renderer error."))
                return msg.get("result", {})
            if "method" in msg:
                self.events.append(msg["method"])

    def wait_for(self, event):
        if event in self.events:
            self.events.remove(event)
            return
        while True:
            msg = self._next()
            if msg.get("method") == event:
                return


def _prepare_html(html, origin):
    html = re.sub(r"<script\b[^>]*>.*?</script\s*>", "", html, flags=re.I | re.S)
    html = re.sub(r"<(iframe|object|embed|frame|frameset)\b[^>]*>(.*?</\1\s*>)?", "", html, flags=re.I | re.S)
    html = re.sub(r"<base\b[^>]*>", "", html, flags=re.I)
    html = re.sub(r"<meta\b[^>]*http-equiv[^>]*>", "", html, flags=re.I)
    safe_origin = html_lib.escape(origin)
    head = (
        f'<base href="{safe_origin}/">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
        f"img-src {safe_origin} data: blob:; style-src {safe_origin} 'unsafe-inline'; "
        f"font-src {safe_origin} data:\">"
    )
    override = (
        "<style>@media print {"
        "html, body { width: 100% !important; max-width: none !important; margin: 0 !important; padding: 0 !important; }"
        ".page-wrapper, .receipt-wrap, .receipt-paper { width: 100% !important; max-width: none !important; margin: 0 !important; }"
        ".receipt-paper { display: block !important; }"
        ".toolbar, .action-bar, .modal-overlay, .balance-modal-overlay, .no-print { display: none !important; }"
        ".receipt-card { page-break-inside: auto !important; }"
        "}</style>"
    )
    if re.search(r"<head\b[^>]*>", html, flags=re.I):
        html = re.sub(r"(<head\b[^>]*>)", lambda m: m.group(1) + head, html, count=1, flags=re.I)
    else:
        html = f"<head>{head}</head>{html}"
    if re.search(r"</body\s*>", html, flags=re.I):
        html = re.sub(r"</body\s*>", lambda m: override + m.group(0), html, count=1, flags=re.I)
    else:
        html += override
    if not html.lstrip().lower().startswith("<!doctype"):
        html = "<!DOCTYPE html>" + html
    return html


def render_receipt(html, origin, paper_size="57mm", asset_loader=None):
    """Render receipt HTML to a monochrome image exactly as wide as the print head."""
    from PIL import Image

    dots, css_width = PAPER_DOTS[paper_size]
    scale = dots / css_width
    document = _prepare_html(html, origin)
    profile = tempfile.mkdtemp(prefix="receipt-render-")
    args = [
        _find_browser(), "--headless=new", "--disable-gpu", "--no-first-run",
        "--no-default-browser-check", "--disable-extensions", "--hide-scrollbars",
        "--remote-debugging-port=0", f"--user-data-dir={profile}",
    ]
    if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0:
        args.append("--no-sandbox")
    proc = subprocess.Popen(
        args + ["about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    ws = None
    try:
        port_file = os.path.join(profile, "DevToolsActivePort")
        deadline = time.time() + 15
        port = None
        while time.time() < deadline and port is None:
            try:
                with open(port_file, encoding="ascii") as fh:
                    port = int(fh.readline().strip())
            except (OSError, ValueError):
                time.sleep(0.05)
        if port is None:
            raise ThermalPrintError("The receipt renderer did not start.")

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", "/json/list")
        targets = json.loads(conn.getresponse().read())
        conn.close()
        page = next(t for t in targets if t.get("type") == "page")
        ws = _WebSocket(page["webSocketDebuggerUrl"])
        cdp = _CDP(ws, origin.lower(), asset_loader)

        cdp.call("Page.enable")
        cdp.call("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
        cdp.call("Emulation.setEmulatedMedia", {"media": "print"})
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": css_width, "height": 800, "deviceScaleFactor": scale, "mobile": False,
        })
        frame_id = cdp.call("Page.getFrameTree")["frameTree"]["frame"]["id"]
        cdp.events.clear()
        cdp.call("Page.setDocumentContent", {"frameId": frame_id, "html": document})
        cdp.wait_for("Page.loadEventFired")

        measure = cdp.call("Runtime.evaluate", {
            "expression": (
                "(async () => { await document.fonts.ready;"
                " await Promise.all([...document.images].map(i => i.decode().catch(() => {})));"
                " const el = document.querySelector('.page-wrapper, .receipt-wrap, .receipt-paper');"
                " if (!el) return 0; return Math.ceil(el.getBoundingClientRect().bottom); })()"
            ),
            "awaitPromise": True,
            "returnByValue": True,
        })
        height = int(measure.get("result", {}).get("value") or 0)
        if height <= 0:
            raise ThermalPrintError("No receipt content was found to print.")
        height = min(height, 12000)

        shot = cdp.call("Page.captureScreenshot", {
            "format": "png",
            "captureBeyondViewport": True,
            "clip": {"x": 0, "y": 0, "width": css_width, "height": height, "scale": 1},
        })
        image = Image.open(io.BytesIO(base64.b64decode(shot["data"]))).convert("L")
    finally:
        if ws:
            ws.close()
        proc.kill()
        proc.wait(timeout=10)
        shutil.rmtree(profile, ignore_errors=True)

    if image.width != dots:
        image = image.resize((dots, max(1, round(image.height * dots / image.width))), Image.LANCZOS)
    mono = image.point(lambda v: 0 if v < 170 else 255).convert("1", dither=Image.NONE)
    bbox = mono.convert("L").point(lambda v: 255 - v).getbbox()
    if not bbox:
        raise ThermalPrintError("The rendered receipt is blank.")
    return mono.crop((0, max(0, bbox[1] - 8), dots, min(mono.height, bbox[3] + 8)))


def to_escpos(image):
    """Encode a monochrome image as ESC/POS raster commands."""
    width_bytes = image.width // 8
    raw = bytes(255 - b for b in image.tobytes())
    out = bytearray(b"\x1b@\x1ba\x00\x1dL\x00\x00")
    row_count = image.height
    band = 128
    for top in range(0, row_count, band):
        rows = min(band, row_count - top)
        out += b"\x1dv0\x00" + struct.pack("<HH", width_bytes, rows)
        out += raw[top * width_bytes:(top + rows) * width_bytes]
    out += b"\x1bd\x04"
    return bytes(out)


def build_receipt_job(html, origin, paper_size="57mm", asset_loader=None):
    if paper_size not in PAPER_DOTS:
        raise ThermalPrintError("Direct printing is only used for thermal paper.")
    with _print_lock:
        return to_escpos(render_receipt(html, origin, paper_size, asset_loader))


def print_receipt_html(html, origin, paper_size="57mm", configured_printer="", asset_loader=None):
    if paper_size not in PAPER_DOTS:
        raise ThermalPrintError("Direct printing is only used for thermal paper.")
    with _print_lock:
        printer = find_thermal_printer(configured_printer)
        if not printer:
            raise ThermalPrintError("No connected receipt printer was found.")
        image = render_receipt(html, origin, paper_size, asset_loader)
        payload = to_escpos(image)
        if printer.get("usb_path"):
            _send_to_usb(printer["usb_path"], payload)
        else:
            _send_to_queue(printer["name"], payload)
        return printer["name"]
