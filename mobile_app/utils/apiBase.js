import AsyncStorage from '@react-native-async-storage/async-storage';
import { API_BASE_URL, SHOW_SERVER_DEBUG } from '../config';

const CUSTOM_SERVER_KEY = 'customServerUrl';

function customServerUrlAllowed() {
  return Boolean(SHOW_SERVER_DEBUG);
}

/** Old tunnels / hosts that should not override the current Tailscale Funnel URL. */
const STALE_HOST_HINTS = [
  'asse.devtunnels.ms',
  'devtunnels.ms',
  'ngrok-free.app',
  'ngrok.io',
  'loca.lt',
  'trycloudflare.com',
  'dmmmsu-alumni.taila7f1de.ts.net',
  'dmmmsu-nluc.taila7f1de.ts.net',
  'taila7f1de.ts.net',
  'cis-developer.tail5a8193.ts.net',
  'tail5a8193.ts.net',
];

/** In-memory cache — avoid AsyncStorage on every API request. */
let cachedBase = null;
let cacheReady = false;
let warmPromise = null;
let cachedSessionId = null;
let sessionReady = false;
let customUrlActive = false;

export function normalizeApiBase(url) {
  if (!url || !String(url).trim()) return '';
  return String(url).trim().replace(/\/+$/, '');
}

function looksStale(url) {
  const lower = String(url || '').toLowerCase();
  if (!lower) return false;
  const current = normalizeApiBase(API_BASE_URL).toLowerCase();
  if (current && lower === current) return false;
  if (lower.includes('.ts.net') && current && lower !== current) return true;
  return STALE_HOST_HINTS.some((hint) => lower.includes(hint));
}

/**
 * Drop saved custom URLs that point at dead/old tunnels so the app
 * picks up the current config.js Tailscale Funnel URL.
 */
export async function migrateStaleCustomServerUrl() {
  try {
    const custom = await AsyncStorage.getItem(CUSTOM_SERVER_KEY);
    // Production APKs always use the bundled BAGNOS URL.
    if (custom && (!customServerUrlAllowed() || looksStale(custom))) {
      await AsyncStorage.removeItem(CUSTOM_SERVER_KEY);
      cachedBase = normalizeApiBase(API_BASE_URL);
      customUrlActive = false;
      cacheReady = true;
      return true;
    }
  } catch {
    // ignore storage errors
  }
  return false;
}

/** Call after Settings changes the server URL. */
export function invalidateApiBaseCache(nextUrl) {
  if (typeof nextUrl === 'string' && nextUrl.trim()) {
    cachedBase = normalizeApiBase(nextUrl);
    cacheReady = true;
  } else {
    cachedBase = null;
    cacheReady = false;
  }
}

export function invalidateSessionCache() {
  cachedSessionId = null;
  sessionReady = false;
}

export function setCachedSessionId(sessionId) {
  cachedSessionId = sessionId || null;
  sessionReady = true;
}

export async function hasCustomServerUrl() {
  if (!customServerUrlAllowed()) {
    customUrlActive = false;
    return false;
  }
  try {
    const custom = normalizeApiBase(await AsyncStorage.getItem(CUSTOM_SERVER_KEY));
    customUrlActive = Boolean(custom);
    return customUrlActive;
  } catch {
    return customUrlActive;
  }
}

/**
 * Warm caches once at app start so first login/API call is fast.
 */
export async function warmConnectionCaches() {
  if (warmPromise) return warmPromise;
  warmPromise = (async () => {
    try {
      await migrateStaleCustomServerUrl();
      const custom = customServerUrlAllowed()
        ? await AsyncStorage.getItem(CUSTOM_SERVER_KEY)
        : null;
      const n = normalizeApiBase(custom);
      customUrlActive = Boolean(n);
      cachedBase = n || cachedBase || normalizeApiBase(API_BASE_URL);
      cacheReady = true;
    } catch {
      customUrlActive = false;
      cachedBase = cachedBase || normalizeApiBase(API_BASE_URL);
      cacheReady = true;
    }
    try {
      cachedSessionId = await AsyncStorage.getItem('sessionId');
      sessionReady = true;
    } catch {
      cachedSessionId = null;
      sessionReady = true;
    }
    return cachedBase;
  })();
  try {
    return await warmPromise;
  } finally {
    // Allow re-warm after invalidate
    if (!cacheReady) warmPromise = null;
  }
}

/** Resolved server root: Settings override when set, otherwise bundled / auto URL. */
export async function getEffectiveApiBase() {
  if (cacheReady && cachedBase) return cachedBase;
  await warmConnectionCaches();
  return cachedBase || normalizeApiBase(API_BASE_URL);
}

/** Sync peek when already warmed (fallback to bundled URL). */
export function getCachedApiBaseSync() {
  return cachedBase || normalizeApiBase(API_BASE_URL);
}

export async function getCachedSessionId() {
  if (sessionReady) return cachedSessionId;
  try {
    cachedSessionId = await AsyncStorage.getItem('sessionId');
  } catch {
    cachedSessionId = null;
  }
  sessionReady = true;
  return cachedSessionId;
}

export { CUSTOM_SERVER_KEY };
