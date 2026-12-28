import AsyncStorage from '@react-native-async-storage/async-storage';
import { connectionService } from '../services/api';
import { getCachedApiBaseSync, getEffectiveApiBase, normalizeApiBase } from './apiBase';
import { ensureServerReady } from './fastConnect';

export { normalizeApiBase };

const BRAND_CACHE_KEY = 'bagnosStoreBrandCache';
let memoryBrand = null;

function logoPathFromValue(value) {
  const raw = value != null ? String(value).trim() : '';
  if (!raw) return '';
  if (raw.startsWith('/')) return raw.split('#')[0];
  try {
    const parsed = new URL(raw);
    return `${parsed.pathname || ''}${parsed.search || ''}`;
  } catch {
    return '';
  }
}

/** Tailscale Funnel hostnames are HTTPS-only; HTTP .ts.net never connects. */
export function upgradePublicLogoUrl(url) {
  const raw = url != null ? String(url).trim() : '';
  if (!raw) return '';
  if (/^http:\/\/[^/?#]+\.ts\.net(?::\d+)?([/?#]|$)/i.test(raw)) {
    return `https://${raw.slice('http://'.length)}`;
  }
  return raw;
}

/** Logo URLs from Django often use localhost; rewrite to the same origin as API calls (tunnel / LAN IP). */
export function resolveStoreLogoUrl(apiBase, logoPath, logoUrlAbsolute) {
  const base = normalizeApiBase(apiBase);
  const path = logoPathFromValue(logoPath) || logoPathFromValue(logoUrlAbsolute);
  if (base && path.startsWith('/')) {
    return upgradePublicLogoUrl(`${base}${path}`);
  }
  return upgradePublicLogoUrl(logoUrlAbsolute);
}

function withCacheBust(logoUrl, cacheKey) {
  const url = upgradePublicLogoUrl(logoUrl);
  const bust = Number(cacheKey);
  if (!url || !(bust > 0)) return url;
  const stripped = url.replace(/([?&])v=\d+/g, '').replace(/[?&]$/, '');
  return `${stripped}${stripped.includes('?') ? '&' : '?'}v=${bust}`;
}

function emptyBrand() {
  return { logoUrl: '', logoPath: '', logoCacheKey: 0, systemName: '' };
}

async function rehydrateBrand(brand, apiBase) {
  if (!brand) return emptyBrand();
  const base = normalizeApiBase(apiBase) || getCachedApiBaseSync();
  const logoPath = brand.logoPath || logoPathFromValue(brand.logoUrl);
  const logoUrl = withCacheBust(
    resolveStoreLogoUrl(base, logoPath, brand.logoUrl),
    brand.logoCacheKey,
  );
  return {
    logoUrl,
    logoPath,
    logoCacheKey: Number(brand.logoCacheKey) || 0,
    systemName: brand.systemName || '',
  };
}

async function readCachedBrand() {
  if (memoryBrand) return memoryBrand;
  try {
    const raw = await AsyncStorage.getItem(BRAND_CACHE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && (parsed.logoUrl || parsed.logoPath || parsed.systemName)) {
      memoryBrand = {
        logoUrl: parsed.logoUrl || '',
        logoPath: parsed.logoPath || logoPathFromValue(parsed.logoUrl),
        logoCacheKey: Number(parsed.logoCacheKey) || 0,
        systemName: parsed.systemName || '',
      };
      return memoryBrand;
    }
  } catch {
    // ignore
  }
  return null;
}

async function writeCachedBrand(brand) {
  memoryBrand = brand;
  try {
    await AsyncStorage.setItem(BRAND_CACHE_KEY, JSON.stringify(brand));
  } catch {
    // ignore
  }
}

/** Last saved logo / name so splash does not wait on a slow server. */
export async function loadCachedStoreBrandAssets() {
  const cached = await readCachedBrand();
  if (!cached) return emptyBrand();
  return rehydrateBrand(cached, getCachedApiBaseSync());
}

async function fetchBrandOnce() {
  const apiBase = await getEffectiveApiBase();
  const data = await connectionService.fetchStoreInfo({ force: true });
  if (!data?.store) return null;
  const logoPath = logoPathFromValue(data.store.logo_path) || logoPathFromValue(data.store.logo_url);
  const logoCacheKey = Number(data.store.logo_cache_key) || 0;
  const logoUrl = withCacheBust(
    resolveStoreLogoUrl(apiBase, data.store.logo_path, data.store.logo_url),
    logoCacheKey,
  );
  const systemName = String(data.store.system_name || '').trim();
  const brand = { logoUrl, logoPath, logoCacheKey, systemName };
  await writeCachedBrand(brand);
  return brand;
}

/** Store logo (Store profile) + system name (Kiosk config) from /api/mobile/store-info/. */
export async function fetchStoreBrandAssets() {
  const cached = await loadCachedStoreBrandAssets();
  try {
    await ensureServerReady().catch(() => {});
    const fresh = await fetchBrandOnce();
    if (fresh && (fresh.logoUrl || fresh.systemName)) return fresh;
    return cached.logoUrl || cached.systemName ? cached : emptyBrand();
  } catch {
    return cached.logoUrl || cached.systemName ? cached : emptyBrand();
  }
}
