"""
mobile_connect_helper.py
========================
DB-free connection hints for the BAGNOS mobile APK.

The ping endpoint uses this so phones can pick the fastest reachable
address (store LAN / Tailscale / public Funnel) without hitting MySQL
or slowing the server.

Usage
-----
    from helper.mobile_connect_helper import build_ping_payload
    payload = build_ping_payload()
"""

from __future__ import annotations

import os
import re
import socket
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

_CACHE_TTL_SEC = 60.0
_cached_hints: Dict[str, Any] | None = None
_cached_at = 0.0
_BASE_DIR = Path(__file__).resolve().parent.parent


def _read_selfhost_env() -> Dict[str, str]:
    path = _BASE_DIR / 'selfhost' / '.env'
    values: Dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, _, value = line.partition('=')
            values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        return values
    return values


def _listen_port() -> str:
    env_port = str(os.environ.get('PORT') or os.environ.get('BAGNOS_PORT') or '').strip()
    if env_port:
        return env_port
    file_port = (_read_selfhost_env().get('PORT') or '').strip()
    return file_port or '8082'


def _public_url() -> str:
    public = (os.environ.get('PUBLIC_URL') or '').strip().rstrip('/')
    if public:
        return public
    domain = (os.environ.get('DOMAIN') or '').strip().rstrip('/')
    cfg = _read_selfhost_env()
    if not public:
        public = (cfg.get('PUBLIC_URL') or '').strip().rstrip('/')
    if public:
        return public
    if not domain:
        domain = (cfg.get('DOMAIN') or '').strip().rstrip('/')
    if domain:
        if domain.startswith('http://') or domain.startswith('https://'):
            return domain
        funnel = (cfg.get('FUNNEL_HTTPS') or os.environ.get('FUNNEL_HTTPS') or '443').strip()
        if funnel and funnel != '443':
            return f'https://{domain}:{funnel}'
        return f'https://{domain}'
    url_file = _BASE_DIR / 'selfhost' / 'logs' / 'public-url.txt'
    try:
        if url_file.is_file():
            saved = url_file.read_text(encoding='utf-8').strip().rstrip('/')
            if saved:
                return saved
    except OSError:
        pass
    return ''


def _is_skipped_ip(ip: str) -> bool:
    return (
        not ip
        or ip.startswith('127.')
        or ip.startswith('169.254.')
        or ip.startswith('0.')
    )


def _is_lan_ip(ip: str) -> bool:
    if ip.startswith('10.') or ip.startswith('192.168.'):
        return True
    if ip.startswith('172.'):
        try:
            second = int(ip.split('.')[1])
        except (IndexError, ValueError):
            return False
        return 16 <= second <= 31
    return False


def _is_tailscale_ip(ip: str) -> bool:
    return ip.startswith('100.')


def _collect_ipv4() -> List[str]:
    found: List[str] = []

    def _add(ip: str) -> None:
        ip = (ip or '').strip()
        if _is_skipped_ip(ip) or ip in found:
            return
        found.append(ip)

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            _add(info[4][0])
    except OSError:
        pass

    # Primary outbound interface — works even when hostname DNS is incomplete.
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.2)
        sock.connect(('8.8.8.8', 80))
        _add(sock.getsockname()[0])
        sock.close()
    except OSError:
        pass

    return found


def _urls_for(ips: List[str], port: str) -> List[str]:
    return [f'http://{ip}:{port}' for ip in ips]


def get_connect_hints(*, force_refresh: bool = False) -> Dict[str, Any]:
    """Return public / LAN / Tailscale URLs. Cached so ping stays cheap."""
    global _cached_hints, _cached_at

    now = time.time()
    if (
        not force_refresh
        and _cached_hints is not None
        and (now - _cached_at) < _CACHE_TTL_SEC
    ):
        return dict(_cached_hints)

    port = _listen_port()
    ips = _collect_ipv4()
    lan_ips = [ip for ip in ips if _is_lan_ip(ip)]
    ts_ips = [ip for ip in ips if _is_tailscale_ip(ip)]

    hints = {
        'public_url': _public_url(),
        'lan_urls': _urls_for(lan_ips, port),
        'tailscale_urls': _urls_for(ts_ips, port),
        'direct_port': int(port) if port.isdigit() else 8082,
        'ping_path': '/api/mobile/ping/',
    }
    _cached_hints = hints
    _cached_at = now
    return dict(hints)


def public_absolute_uri(request, path: str) -> str:
    """
    Absolute media/static URL for phones.

    Tailscale Funnel is HTTPS-only. Waitress still sees HTTP, and Funnel does
    not always send X-Forwarded-Proto, so request.build_absolute_uri() can
    emit http://<funnel-host>/media/... which the production APK cannot load.
    """
    raw = (path or '').strip()
    if not raw:
        return ''
    if raw.startswith('https://'):
        return raw
    if raw.startswith('http://'):
        host_part = raw[len('http://'):].split('/')[0].split(':')[0].lower()
        if host_part.endswith('.ts.net'):
            return 'https://' + raw[len('http://'):]
        return raw

    media_path = raw if raw.startswith('/') else f'/{raw}'
    public = _public_url()
    host = ''
    try:
        host = (request.get_host() or '').split(':')[0].strip().lower()
    except Exception:
        host = ''

    public_host = ''
    if public:
        public_host = public.split('://', 1)[-1].split('/')[0].split(':')[0].strip().lower()

    forwarded = ''
    try:
        forwarded = (request.META.get('HTTP_X_FORWARDED_PROTO') or '').split(',')[0].strip().lower()
    except Exception:
        forwarded = ''

    funnel_request = bool(
        host.endswith('.ts.net')
        or (public_host and host == public_host)
        or forwarded == 'https'
        or bool(getattr(request, 'is_secure', lambda: False)())
    )
    if public.startswith('https://') and funnel_request:
        return f'{public}{media_path}'

    try:
        uri = request.build_absolute_uri(media_path)
    except Exception:
        uri = media_path

    if uri.startswith('http://') and (
        host.endswith('.ts.net') or (public_host and host == public_host)
    ):
        return 'https://' + uri[len('http://'):]
    return uri


_PACKAGED_APP_UA = re.compile(r'^[A-Za-z0-9_.\-]+/\d+(?:\.\d+)+$')
_NON_APP_UA_PREFIXES = (
    'mozilla', 'curl', 'wget', 'node', 'python', 'expo', 'axios', 'postman',
    'insomnia', 'go-http', 'java', 'okhttp', 'undici', 'httpie', 'libwww',
)


def supports_header_session(request) -> bool:
    """Newer mobile builds carry their session in an Authorization header."""
    try:
        if (request.GET.get('session') or '').lower() == 'header':
            return True
        auth = (request.META.get('HTTP_AUTHORIZATION') or '').strip().lower()
        return auth.startswith('session ')
    except Exception:
        return False


def is_legacy_mobile_app(request) -> bool:
    """
    Packaged APK builds that rely only on the native cookie jar.
    Their session cookie is tied to the host used at login.
    """
    if supports_header_session(request):
        return False
    ua = (request.META.get('HTTP_USER_AGENT') or '').strip()
    if not ua or ua.lower().startswith(_NON_APP_UA_PREFIXES):
        return False
    return bool(_PACKAGED_APP_UA.match(ua))


def legacy_public_redirect_base(request) -> str:
    """
    Public HTTPS base when a cookie-only APK reached the server through a
    direct LAN / Tailscale address. Empty when no switch is needed.
    """
    if not is_legacy_mobile_app(request):
        return ''
    hints = get_connect_hints()
    public = hints.get('public_url') or ''
    if not public.startswith('https://'):
        return ''
    try:
        host = (request.get_host() or '').split(':')[0].strip().lower()
    except Exception:
        return ''
    if not (_is_lan_ip(host) or _is_tailscale_ip(host)):
        return ''
    return public


def build_ping_payload(request=None) -> Dict[str, Any]:
    """JSON body for GET /api/mobile/ping/ — no database access."""
    hints = get_connect_hints()

    if request is not None and not supports_header_session(request):
        public = hints.get('public_url') or ''
        if public.startswith('https://'):
            # Cookie-only clients lose their session when they change hosts.
            hints['lan_urls'] = []
            hints['tailscale_urls'] = []
            if legacy_public_redirect_base(request):
                return {
                    'success': False,
                    'status': 'use_public_url',
                    'pong': False,
                    'server_time': int(time.time()),
                    'connect': hints,
                }

    return {
        'success': True,
        'status': 'ok',
        'pong': True,
        'server_time': int(time.time()),
        'connect': hints,
    }


def split_direct_urls(hints: Dict[str, Any] | None = None) -> Tuple[List[str], List[str]]:
    data = hints or get_connect_hints()
    return list(data.get('lan_urls') or []), list(data.get('tailscale_urls') or [])
