/**
 * serverConnect.js
 * ----------------
 * One helper for the APK to reach BAGNOS quickly without hammering the server.
 *
 * - Pings /api/mobile/ping/ only (no DB)
 * - Races public Funnel, last-good URL, and advertised LAN / Tailscale URLs
 * - Caches the winner so login and later screens skip extra probes
 * - Deduplicates in-flight checks so many screens share one request
 */
import axios from 'axios';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { API_BASE_URL } from '../config';
import {
  getEffectiveApiBase,
  getCachedApiBaseSync,
  invalidateApiBaseCache,
  normalizeApiBase,
  warmConnectionCaches,
  hasCustomServerUrl,
} from './apiBase';

export const LAST_GOOD_SERVER_KEY = 'bagnosLastGoodServerUrl';
export const CONNECT_HINTS_KEY = 'bagnosServerConnectHints';

export const FAST_PING_TIMEOUT_MS = 6000;
export const LAN_PING_TIMEOUT_MS = 1800;
export const FAST_REQUEST_TIMEOUT_MS = {
  excellent: 12000,
  good: 15000,
  poor: 20000,
  offline: 15000,
  default: 15000,
};

const RECENT_OK_MS = 25000;
// session=header tells the server this build carries its session in a header,
// so it may advertise LAN / Tailscale addresses.
const PING_PATH = '/api/mobile/ping/?session=header';

let chosenUrl = null;
let lastSuccessAt = 0;
let lastLatency = null;
let lastHints = { public_url: '', lan_urls: [], tailscale_urls: [] };
let connectPromise = null;
let lastGoodLoaded = false;
let lastGoodUrl = '';

function uniqueUrls(list) {
  const out = [];
  (list || []).forEach((raw) => {
    const n = normalizeApiBase(raw);
    if (n && !out.includes(n)) out.push(n);
  });
  return out;
}

function isDirectHttpUrl(url) {
  const lower = String(url || '').toLowerCase();
  return lower.startsWith('http://');
}

function timeoutForUrl(url, overrideMs) {
  if (overrideMs) return overrideMs;
  return isDirectHttpUrl(url) ? LAN_PING_TIMEOUT_MS : FAST_PING_TIMEOUT_MS;
}

function pingLooksOk(status, data) {
  if (status < 200 || status >= 300) return false;
  if (!data || typeof data !== 'object') return status === 200;
  return data.pong === true || data.success === true || data.status === 'ok';
}

function rememberHints(data) {
  const connect = data && typeof data === 'object' ? data.connect : null;
  if (!connect || typeof connect !== 'object') return;
  lastHints = {
    public_url: normalizeApiBase(connect.public_url || ''),
    lan_urls: uniqueUrls(connect.lan_urls || []),
    tailscale_urls: uniqueUrls(connect.tailscale_urls || []),
  };
  AsyncStorage.setItem(CONNECT_HINTS_KEY, JSON.stringify(lastHints)).catch(() => {});
}

async function loadPersistedConnectState() {
  if (lastGoodLoaded) return;
  lastGoodLoaded = true;
  try {
    const [savedGood, savedHints] = await Promise.all([
      AsyncStorage.getItem(LAST_GOOD_SERVER_KEY),
      AsyncStorage.getItem(CONNECT_HINTS_KEY),
    ]);
    lastGoodUrl = normalizeApiBase(savedGood);
    if (savedHints) {
      const parsed = JSON.parse(savedHints);
      lastHints = {
        public_url: normalizeApiBase(parsed.public_url || ''),
        lan_urls: uniqueUrls(parsed.lan_urls || []),
        tailscale_urls: uniqueUrls(parsed.tailscale_urls || []),
      };
    }
  } catch {
    lastGoodUrl = '';
  }
}

async function persistWinner(url) {
  const n = normalizeApiBase(url);
  if (!n) return;
  chosenUrl = n;
  lastGoodUrl = n;
  lastSuccessAt = Date.now();
  try {
    await AsyncStorage.setItem(LAST_GOOD_SERVER_KEY, n);
  } catch {
    // ignore
  }
  const custom = await hasCustomServerUrl();
  if (!custom) {
    invalidateApiBaseCache(n);
  }
}

async function pingUrl(url, timeoutMs) {
  const root = normalizeApiBase(url);
  const start = Date.now();
  if (!root) {
    return { connected: false, url: '', latency: 0, error: 'Missing server URL' };
  }
  try {
    const response = await axios.get(`${root}${PING_PATH}`, {
      timeout: timeoutForUrl(root, timeoutMs),
      validateStatus: () => true,
      headers: {
        Accept: 'application/json',
      },
    });
    const latency = Date.now() - start;
    const connected = pingLooksOk(response.status, response.data);
    if (connected) rememberHints(response.data);
    return {
      connected,
      url: root,
      latency,
      status: response.status,
      data: response.data,
      error: connected ? null : `HTTP ${response.status}`,
    };
  } catch (err) {
    return {
      connected: false,
      url: root,
      latency: Date.now() - start,
      error: (err && err.message) || 'Network error',
    };
  }
}

function pickWinner(results) {
  const ok = (results || []).filter((r) => r && r.connected);
  if (!ok.length) return null;
  ok.sort((a, b) => a.latency - b.latency);
  const fastest = ok[0];
  const lan = ok.filter((r) => isDirectHttpUrl(r.url)).sort((a, b) => a.latency - b.latency)[0];
  // Prefer a direct LAN / Tailscale hit when it is close to the fastest path.
  // That keeps Funnel free for members who are off the store network.
  if (lan && lan.latency <= fastest.latency + 250) return lan;
  return fastest;
}

async function collectCandidates() {
  await warmConnectionCaches();
  await loadPersistedConnectState();

  const custom = await hasCustomServerUrl();
  const effective = await getEffectiveApiBase();
  const bundled = normalizeApiBase(API_BASE_URL);

  if (custom) {
    return uniqueUrls([effective, bundled, lastGoodUrl]);
  }

  return uniqueUrls([
    lastGoodUrl,
    chosenUrl,
    bundled,
    lastHints.public_url,
    ...(lastHints.lan_urls || []),
    ...(lastHints.tailscale_urls || []),
  ]).slice(0, 5);
}

async function raceCandidates(urls, timeoutMs) {
  const list = uniqueUrls(urls);
  if (!list.length) {
    return { connected: false, url: normalizeApiBase(API_BASE_URL), error: 'No server URL' };
  }

  return new Promise((resolve) => {
    const results = [];
    let pending = list.length;
    let settled = false;
    let publicOkAt = 0;
    let lanGraceTimer = null;

    const finish = () => {
      if (settled) return;
      settled = true;
      if (lanGraceTimer) clearTimeout(lanGraceTimer);
      const winner = pickWinner(results);
      if (winner) {
        resolve(winner);
        return;
      }
      resolve({
        connected: false,
        url: list[0],
        latency: Math.max(...results.map((r) => r.latency || 0), 0),
        error: (results.find((r) => r.error) || {}).error || 'Cannot reach server',
        results,
      });
    };

    list.forEach((url) => {
      pingUrl(url, timeoutMs).then((result) => {
        results.push(result);
        pending -= 1;

        if (result.connected && isDirectHttpUrl(result.url)) {
          finish();
          return;
        }

        if (result.connected && !publicOkAt) {
          publicOkAt = Date.now();
          const waitingOnLan = list.some((candidate) => isDirectHttpUrl(candidate));
          if (waitingOnLan) {
            // Give LAN a short chance, but do not wait the full LAN timeout on mobile data.
            lanGraceTimer = setTimeout(finish, 400);
          } else {
            finish();
            return;
          }
        }

        if (pending <= 0) finish();
      });
    });
  });
}

/**
 * Find the fastest working BAGNOS URL and remember it.
 * Safe to call from many screens — concurrent callers share one race.
 */
export async function connectToFastestServer({ force = false, timeoutMs } = {}) {
  if (
    !force &&
    chosenUrl &&
    lastSuccessAt &&
    Date.now() - lastSuccessAt < RECENT_OK_MS
  ) {
    return {
      connected: true,
      url: chosenUrl,
      latency: lastLatency,
      cached: true,
    };
  }

  if (connectPromise) return connectPromise;

  connectPromise = (async () => {
    const candidates = await collectCandidates();
    let result = await raceCandidates(candidates, timeoutMs);

    // First public ping may have just taught us LAN URLs — try those once.
    if (result.connected) {
      const extra = uniqueUrls([
        ...(lastHints.lan_urls || []),
        ...(lastHints.tailscale_urls || []),
      ]).filter((url) => !candidates.includes(url));
      if (extra.length && !isDirectHttpUrl(result.url)) {
        const lanRace = await raceCandidates(extra, LAN_PING_TIMEOUT_MS);
        if (lanRace.connected) {
          const picked = pickWinner([result, lanRace]);
          if (picked) result = picked;
        }
      }
      lastLatency = result.latency;
      await persistWinner(result.url);
      return result;
    }

    // Last-good / custom path failed — fall back to the bundled Funnel URL.
    const bundled = normalizeApiBase(API_BASE_URL);
    if (bundled && !candidates.includes(bundled)) {
      const fallback = await pingUrl(bundled, timeoutMs || FAST_PING_TIMEOUT_MS);
      if (fallback.connected) {
        lastLatency = fallback.latency;
        await persistWinner(fallback.url);
        return fallback;
      }
    }

    return result;
  })();

  try {
    return await connectPromise;
  } finally {
    connectPromise = null;
  }
}

/** App start: warm storage, then pick the fastest server in the background. */
export async function warmupServerConnection() {
  await warmConnectionCaches();
  await loadPersistedConnectState();
  if (lastGoodUrl) {
    chosenUrl = lastGoodUrl;
    const custom = await hasCustomServerUrl();
    if (!custom) invalidateApiBaseCache(lastGoodUrl);
  }
  return connectToFastestServer({ force: true });
}

/** Cheap gate before API work. Skips the network if we succeeded recently. */
export async function ensureServerReady() {
  if (chosenUrl && lastSuccessAt && Date.now() - lastSuccessAt < RECENT_OK_MS) {
    return chosenUrl;
  }
  const result = await connectToFastestServer();
  return result.url || getCachedApiBaseSync();
}

export function noteServerSuccess(latency) {
  lastSuccessAt = Date.now();
  if (typeof latency === 'number') lastLatency = latency;
  const current = getCachedApiBaseSync();
  if (current) chosenUrl = current;
}

export function noteServerFailure() {
  // Keep the last good URL; the next ensureServerReady() will re-race if stale.
  if (lastSuccessAt && Date.now() - lastSuccessAt > RECENT_OK_MS) {
    lastSuccessAt = 0;
  }
}

export function getConnectState() {
  return {
    url: chosenUrl || getCachedApiBaseSync(),
    latency: lastLatency,
    lastSuccessAt,
    hints: { ...lastHints },
  };
}

/**
 * One-shot reachability check used by login / Settings.
 * Uses the light ping endpoint only.
 */
export async function pingServer(timeoutMs = FAST_PING_TIMEOUT_MS) {
  const ready = await connectToFastestServer({ timeoutMs });
  if (ready.connected) return ready;
  const baseURL = await getEffectiveApiBase();
  return {
    connected: false,
    url: baseURL,
    latency: ready.latency || 0,
    error: ready.error || 'Network error',
  };
}

/** Test one URL (Settings) without changing the active server. */
export async function pingServerUrl(url, timeoutMs) {
  return pingUrl(url, timeoutMs);
}
