"""
site_fast_open_helper.py
========================
Makes the BAGNOS website open quickly on any computer.

Public Funnel URL:
    https://win-qlhqc77q5oc.taildf4074.ts.net/

The helper:
- Caches store branding so login / every page skip extra DB hits
- Serves a small web logo instead of the 300 KB original
- Exposes a DB-free /ping/ for the browser helper
- Caches dashboard HTML briefly so reopening loads data fast
- Adds long cache headers for static files and media

Usage
-----
    from helper.site_fast_open_helper import login_brand_context, build_site_ping_payload
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse

logger = logging.getLogger(__name__)

BRAND_CACHE_KEY = 'site_fast_open_brand_v1'
BRAND_CACHE_TTL = 180
DASH_GEN_KEY = 'site_fast_open_dash_gen'
DASH_HTML_TTL = 25
WEB_LOGO_MAX_SIDE = 256
STATIC_MAX_AGE = 86400
MEDIA_MAX_AGE = 86400

_STATIC_PREFIXES = ('/static/',)
_MEDIA_PREFIXES = ('/media/',)
_HTML_SKIP_PREFIXES = (
    '/static/',
    '/media/',
    '/api/',
    '/health/',
    '/ping/',
    '/site-boot/',
)


class _LogoRef:
    """Tiny stand-in so templates can keep using store_profile.logo.url."""

    def __init__(self, url: str):
        self.url = url
        self.name = url

    def __bool__(self) -> bool:
        return bool(self.url)


class CachedStoreProfile:
    """Cached branding object compatible with login.html."""

    def __init__(self, data: Dict[str, Any]):
        self.store_name = data.get('store_name') or 'BAGNOS MPC'
        self.show_store_name = bool(data.get('show_store_name', True))
        logo_url = (data.get('web_logo_url') or data.get('logo_url') or '').strip()
        self.logo = _LogoRef(logo_url) if logo_url else None
        self.original_logo_url = (data.get('logo_url') or '').strip()


def _cache_get(key: str, default=None):
    try:
        value = cache.get(key, default)
        return default if value is None else value
    except Exception as exc:
        logger.debug('site fast-open cache get failed for %s: %s', key, exc)
        return default


def _cache_set(key: str, value, timeout: Optional[int]) -> None:
    try:
        cache.set(key, value, timeout)
    except Exception as exc:
        logger.debug('site fast-open cache set failed for %s: %s', key, exc)


def invalidate_brand_cache() -> None:
    try:
        cache.delete(BRAND_CACHE_KEY)
    except Exception:
        pass


def bump_dashboard_generation() -> None:
    """Drop cached dashboard HTML after sales / stock / member changes."""
    _cache_set(DASH_GEN_KEY, int(time.time()), None)


def _dashboard_generation() -> int:
    value = _cache_get(DASH_GEN_KEY, 0)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def ensure_web_logo(logo_field) -> str:
    """
    Build a small PNG for the website login / header.

    The original store logo is ~328 KB and slows Funnel opens on other PCs.
    Returns a MEDIA_URL path, or the original URL if resizing is unavailable.
    """
    if not logo_field:
        return ''
    try:
        original_url = logo_field.url
    except Exception:
        return ''

    try:
        source_path = Path(logo_field.path)
    except Exception:
        return original_url
    if not source_path.is_file():
        return original_url

    try:
        mtime = int(source_path.stat().st_mtime)
    except OSError:
        return original_url

    stem = source_path.stem.replace(' ', '_')[:80] or 'store_logo'
    rel_dir = Path('store_logos') / 'web'
    # Login paints the seal at ~112px; 256px covers retina and stays small on Funnel.
    webp_name = f'{stem}-{mtime}-w{WEB_LOGO_MAX_SIDE}.webp'
    png_name = f'{stem}-{mtime}-w{WEB_LOGO_MAX_SIDE}.png'
    webp_rel = (rel_dir / webp_name).as_posix()
    png_rel = (rel_dir / png_name).as_posix()
    webp_path = Path(settings.MEDIA_ROOT) / webp_rel
    png_path = Path(settings.MEDIA_ROOT) / png_rel
    media_prefix = settings.MEDIA_URL.rstrip('/')

    if webp_path.is_file() and webp_path.stat().st_size > 0:
        return f'{media_prefix}/{webp_rel}'
    if png_path.is_file() and 0 < png_path.stat().st_size < 80_000:
        return f'{media_prefix}/{png_rel}'

    try:
        from PIL import Image
    except Exception:
        return original_url

    try:
        webp_path.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(source_path) as img:
            img = img.convert('RGBA')
            img.thumbnail((WEB_LOGO_MAX_SIDE, WEB_LOGO_MAX_SIDE), Image.Resampling.LANCZOS)
            try:
                img.save(webp_path, format='WEBP', quality=82, method=6)
                if webp_path.is_file() and webp_path.stat().st_size > 0:
                    return f'{media_prefix}/{webp_rel}'
            except Exception:
                pass
            img.save(png_path, format='PNG', optimize=True, compress_level=9)
        if png_path.is_file() and png_path.stat().st_size > 0:
            return f'{media_prefix}/{png_rel}'
        return original_url
    except Exception as exc:
        logger.warning('Could not build web logo from %s: %s', source_path, exc)
        return original_url


def get_cached_store_brand(*, force_refresh: bool = False) -> Dict[str, Any]:
    """Store name, logo URLs, and system name. Cached so login stays cheap."""
    if not force_refresh:
        cached = _cache_get(BRAND_CACHE_KEY)
        if isinstance(cached, dict) and cached.get('system_name'):
            return dict(cached)

    data: Dict[str, Any] = {
        'store_name': 'BAGNOS MPC',
        'show_store_name': True,
        'logo_url': '',
        'web_logo_url': '',
        'system_name': 'Self Checkout',
    }
    try:
        from admin_panel.models import KioskConfig, StoreProfile

        profile = StoreProfile.get()
        kiosk = KioskConfig.get()
        data['store_name'] = (profile.store_name or '').strip() or data['store_name']
        data['show_store_name'] = bool(profile.show_store_name)
        data['system_name'] = (kiosk.system_name or '').strip() or data['system_name']
        if profile.logo:
            try:
                data['logo_url'] = profile.logo.url
            except Exception:
                data['logo_url'] = ''
            data['web_logo_url'] = ensure_web_logo(profile.logo) or data['logo_url']
    except Exception as exc:
        logger.warning('site fast-open branding lookup failed: %s', exc)

    _cache_set(BRAND_CACHE_KEY, data, BRAND_CACHE_TTL)
    return dict(data)


def get_cached_system_name() -> str:
    return get_cached_store_brand().get('system_name') or 'Self Checkout'


def login_brand_context() -> Dict[str, Any]:
    """Context for the root login page."""
    brand = get_cached_store_brand()
    return {
        'store_profile': CachedStoreProfile(brand),
        'web_logo_url': brand.get('web_logo_url') or brand.get('logo_url') or '',
        'kiosk_system_name': brand.get('system_name') or 'Self Checkout',
    }


def build_site_ping_payload() -> Dict[str, Any]:
    """JSON for GET /ping/ — no database access after branding is warm."""
    from helper.mobile_connect_helper import get_connect_hints

    brand = _cache_get(BRAND_CACHE_KEY) or {}
    hints = get_connect_hints()
    return {
        'success': True,
        'status': 'ok',
        'pong': True,
        'server_time': int(time.time()),
        'system_name': brand.get('system_name') or '',
        'logo_url': brand.get('web_logo_url') or brand.get('logo_url') or '',
        'public_url': hints.get('public_url') or '',
        'ping_path': '/ping/',
    }


def build_boot_payload() -> Dict[str, Any]:
    """JSON for GET /site-boot/ — branding the browser can reuse."""
    brand = get_cached_store_brand()
    payload = build_site_ping_payload()
    payload.update({
        'store_name': brand.get('store_name') or '',
        'show_store_name': bool(brand.get('show_store_name', True)),
        'logo_url': brand.get('web_logo_url') or brand.get('logo_url') or '',
        'system_name': brand.get('system_name') or '',
    })
    return payload


def _dashboard_cache_key(request) -> str:
    session_key = ''
    try:
        session_key = request.session.session_key or ''
    except Exception:
        session_key = ''
    user_id = getattr(getattr(request, 'user', None), 'id', '') or ''
    return (
        f"site_dash_html:{_dashboard_generation()}:{user_id}:"
        f"{session_key}:{request.get_full_path()}"
    )


def get_cached_dashboard_response(request) -> Optional[HttpResponse]:
    if request.method != 'GET':
        return None
    if request.GET.get('nocache') == '1':
        return None
    try:
        if not request.session.session_key:
            return None
    except Exception:
        return None
    cached = _cache_get(_dashboard_cache_key(request))
    if not isinstance(cached, dict) or not cached.get('content'):
        return None
    response = HttpResponse(cached['content'], content_type=cached.get('content_type') or 'text/html; charset=utf-8')
    response['X-Bagnos-Cache'] = 'HIT'
    return response


def store_dashboard_response(request, response) -> HttpResponse:
    if request.method != 'GET' or getattr(response, 'status_code', 0) != 200:
        return response
    try:
        storage = getattr(request, '_messages', None)
        queued = getattr(storage, '_queued_messages', None) if storage is not None else None
        if queued:
            return response
    except Exception:
        pass
    try:
        if hasattr(response, 'render') and not getattr(response, 'is_rendered', True):
            response.render()
        content = response.content
        if not content:
            return response
        _cache_set(
            _dashboard_cache_key(request),
            {
                'content': content,
                'content_type': response.get('Content-Type') or 'text/html; charset=utf-8',
            },
            DASH_HTML_TTL,
        )
        response['X-Bagnos-Cache'] = 'MISS'
    except Exception as exc:
        logger.debug('dashboard html cache store failed: %s', exc)
    return response


def apply_fast_headers(request, response):
    """Long-cache static/media; keep HTML fresh; mark ping as uncached."""
    path = getattr(request, 'path', '') or ''
    if not hasattr(response, '__setitem__'):
        return response

    if path.startswith(_STATIC_PREFIXES) or path.startswith(_MEDIA_PREFIXES):
        if 'Cache-Control' not in response:
            max_age = STATIC_MAX_AGE if path.startswith(_STATIC_PREFIXES) else MEDIA_MAX_AGE
            response['Cache-Control'] = f'public, max-age={max_age}'
        response['X-Bagnos-Fast-Open'] = 'asset'
        return response

    if path in ('/ping/', '/site-boot/'):
        response['Cache-Control'] = 'no-store'
        return response

    if (
        request.method == 'GET'
        and getattr(response, 'status_code', 0) == 200
        and 'text/html' in (response.get('Content-Type') or '')
        and not path.startswith(_HTML_SKIP_PREFIXES)
    ):
        response.setdefault('X-Bagnos-Fast-Open', 'html')
    return response


class SiteFastOpenMiddleware:
    """Attach cache / timing headers so other computers reopen the site faster."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started = time.perf_counter()
        response = self.get_response(request)
        try:
            apply_fast_headers(request, response)
            if 'X-Response-Time' not in response:
                elapsed_ms = (time.perf_counter() - started) * 1000
                response['X-Response-Time'] = f'{elapsed_ms:.1f}ms'
        except Exception:
            pass
        return response


def warmup_site() -> None:
    """Fill branding + web logo so the first browser open is already warm."""
    try:
        from django.apps import apps

        for _ in range(200):
            if apps.ready:
                break
            time.sleep(0.01)
        get_cached_store_brand(force_refresh=True)
        from helper.mobile_connect_helper import get_connect_hints

        get_connect_hints(force_refresh=True)
        logger.info('Site fast-open caches warmed')
    except Exception as exc:
        logger.warning('Site fast-open warmup failed: %s', exc)


def register_brand_invalidation_signals() -> None:
    from django.db.models.signals import post_save

    def _clear_brand(sender, **kwargs):
        invalidate_brand_cache()

    try:
        from admin_panel.models import KioskConfig, StoreProfile

        post_save.connect(_clear_brand, sender=StoreProfile, dispatch_uid='site_fast_open_storeprofile')
        post_save.connect(_clear_brand, sender=KioskConfig, dispatch_uid='site_fast_open_kioskconfig')
    except Exception as exc:
        logger.warning('Could not register brand cache signals: %s', exc)
