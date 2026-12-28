/**
 * Public Funnel entrypoint for BAGNOS.
 * Website + mobile API stay on Django :8082.
 * Expo Go / Metro traffic is forwarded to :8083 when Metro is running.
 *
 * Funnel -> 127.0.0.1:8091 -> Django or Metro
 *
 * Tailscale Funnel is slow for multi-megabyte Metro bundles. Expo Go then shows
 * "Something went wrong" / Failed to download remote update. The mux asks Metro
 * for a minified JS bundle, compresses it, and caches the result.
 */
const http = require('http');
const net = require('net');
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');

const LISTEN_HOST = '127.0.0.1';
const LISTEN_PORT = Number(process.env.FUNNEL_MUX_PORT || 8091);
const DJANGO_PORT = Number(process.env.BAGNOS_PORT || 8082);
const METRO_PORT = Number(process.env.EXPO_METRO_PORT || 8083);
const LOG_FILE = path.join(__dirname, '..', 'logs', 'funnel-mux.log');
const bundleCache = new Map();
const BUNDLE_CACHE_LIMIT = 6;
const assetCache = new Map();
const ASSET_CACHE_LIMIT = 40;
const ASSET_CACHE_MAX_BYTES = 2 * 1024 * 1024;
const ASSET_CACHE_TTL_MS = 5 * 60 * 1000;

function logLine(msg) {
  const line = `${new Date().toISOString()} ${msg}\n`;
  try {
    fs.mkdirSync(path.dirname(LOG_FILE), { recursive: true });
    fs.appendFileSync(LOG_FILE, line);
  } catch (_) {
    /* logging must never break the proxy */
  }
}

function requestPath(url) {
  return String(url || '/').split('?')[0];
}

function isBundleRequest(req) {
  return req.method === 'GET' && requestPath(req.url).endsWith('.bundle');
}

function metroPortOpen(callback) {
  const socket = net.connect(METRO_PORT, '127.0.0.1');
  let settled = false;
  const finish = (open) => {
    if (settled) return;
    settled = true;
    socket.destroy();
    callback(open);
  };
  socket.setTimeout(1200);
  socket.on('connect', () => finish(true));
  socket.on('timeout', () => finish(false));
  socket.on('error', () => finish(false));
}

function handlePackagerStatus(req, res) {
  const started = Date.now();
  metroPortOpen((open) => {
    const body = open ? 'packager-status:running' : 'packager-status:stopped';
    res.writeHead(open ? 200 : 503, {
      'Content-Type': 'text/plain; charset=utf-8',
      'Cache-Control': 'no-store',
      'Content-Length': String(Buffer.byteLength(body)),
    });
    res.end(body);
    logLine(
      `  done ${open ? 200 : 503} ${Date.now() - started}ms status-probe GET /status`
    );
  });
}

function isExpoRequest(req) {
  const headers = req.headers || {};
  const url = String(req.url || '/');
  const pathName = requestPath(url);
  const accept = String(headers.accept || '').toLowerCase();
  const upgrade = String(headers.upgrade || '').toLowerCase();

  if (
    headers['expo-platform'] ||
    headers['exponent-platform'] ||
    headers['expo-client'] ||
    headers['expo-protocol-version'] ||
    headers['expo-runtime-version']
  ) {
    return true;
  }
  if (accept.includes('application/expo+json') || accept.includes('multipart/mixed')) {
    return true;
  }
  if (
    pathName.startsWith('/node_modules/') ||
    pathName.startsWith('/assets') ||
    pathName.startsWith('/_expo') ||
    pathName.startsWith('/message') ||
    pathName.startsWith('/inspector') ||
    pathName.startsWith('/hot') ||
    pathName.startsWith('/symbolicate') ||
    pathName.startsWith('/logs') ||
    pathName === '/status' ||
    pathName.endsWith('.bundle') ||
    pathName.endsWith('.map')
  ) {
    return true;
  }
  if (/[?&]platform=(android|ios|web)\b/i.test(url)) {
    return true;
  }
  if (upgrade === 'websocket' && (pathName.startsWith('/message') || pathName.startsWith('/hot'))) {
    return true;
  }
  return false;
}

function targetPort(req) {
  return isExpoRequest(req) ? METRO_PORT : DJANGO_PORT;
}

function normalizeBundlePath(raw) {
  const parsed = new URL(String(raw || '/'), 'http://metro.local');
  const entries = [...parsed.searchParams.entries()].sort((a, b) => {
    if (a[0] === b[0]) return String(a[1]).localeCompare(String(b[1]));
    return a[0].localeCompare(b[0]);
  });
  const query = new URLSearchParams(entries).toString();
  return query ? `${parsed.pathname}?${query}` : parsed.pathname;
}

function metroRequestPath(req) {
  const raw = String(req.url || '/');
  if (!requestPath(raw).endsWith('.bundle')) return raw;
  const parsed = new URL(raw, 'http://metro.local');
  // Expo Go's manifest URL omits minify=false, so force the smaller bundle.
  parsed.searchParams.set('minify', 'true');
  // Hermes bytecode gzips poorly over Funnel (~1.2 MB). Minified JS is ~0.77 MB
  // gzipped, and Expo Go / Hermes can compile that JS on the phone.
  if (parsed.searchParams.get('platform') !== 'web') {
    parsed.searchParams.set('transform.bytecode', '0');
  }
  return normalizeBundlePath(parsed.pathname + parsed.search);
}

function clientEncoding(req) {
  const ae = String((req.headers || {})['accept-encoding'] || '').toLowerCase();
  if (/\bbr\b/.test(ae)) return 'br';
  if (/\bgzip\b/.test(ae)) return 'gzip';
  return '';
}

function isCompressible(contentType) {
  const ct = String(contentType || '').toLowerCase();
  if (!ct) return false;
  if (/\b(image|audio|video|font)\b/.test(ct) || /woff2?|octet-stream|zip|gzip/.test(ct)) {
    return false;
  }
  return /javascript|json|text\/|xml|svg|multipart|urlencoded|expo/.test(ct);
}

function compressBuffer(buf, encoding) {
  if (encoding === 'br') {
    return zlib.brotliCompressSync(buf, {
      params: { [zlib.constants.BROTLI_PARAM_QUALITY]: 5 },
    });
  }
  if (encoding === 'gzip') {
    return zlib.gzipSync(buf, { level: 6 });
  }
  return buf;
}

function rememberBundle(key, value) {
  if (bundleCache.has(key)) bundleCache.delete(key);
  bundleCache.set(key, value);
  while (bundleCache.size > BUNDLE_CACHE_LIMIT) {
    const oldest = bundleCache.keys().next().value;
    bundleCache.delete(oldest);
  }
}

function sendCachedBundle(req, res, cached, started) {
  const headersOut = { ...cached.headers };
  res.writeHead(cached.statusCode, headersOut);
  res.end(cached.body);
  res.on('finish', () => {
    logLine(
      `  done ${cached.statusCode} ${Date.now() - started}ms cache=1 enc=${cached.encoding || '-'} bytes=${cached.body.length} GET ${requestPath(req.url)}`
    );
  });
}

function proxyBundle(req, res) {
  const started = Date.now();
  const upstreamPath = metroRequestPath(req);
  const encoding = clientEncoding(req);
  const cacheKey = `${upstreamPath}::${encoding || 'identity'}::${req.headers.accept || ''}`;
  const cached = bundleCache.get(cacheKey);
  logLine(
    `${req.method} ${req.url} -> :${METRO_PORT} as ${upstreamPath} ua=${req.headers['user-agent'] || '-'} enc=${encoding || '-'} accept=${req.headers.accept || '-'}`
  );
  if (cached) {
    sendCachedBundle(req, res, cached, started);
    return;
  }

  const headers = { ...req.headers, host: req.headers.host || `127.0.0.1:${METRO_PORT}` };
  headers['accept-encoding'] = 'identity';
  const upstream = http.request(
    {
      hostname: '127.0.0.1',
      port: METRO_PORT,
      path: upstreamPath,
      method: 'GET',
      headers,
    },
    (up) => {
      const chunks = [];
      up.on('data', (chunk) => chunks.push(chunk));
      up.on('end', () => {
        const raw = Buffer.concat(chunks);
        const headersOut = { ...up.headers };
        const useEnc =
          (up.statusCode || 0) === 200 && encoding && isCompressible(headersOut['content-type'])
            ? encoding
            : '';
        const body = useEnc ? compressBuffer(raw, useEnc) : raw;
        delete headersOut['content-length'];
        delete headersOut['transfer-encoding'];
        if (useEnc) {
          headersOut['content-encoding'] = useEnc;
          headersOut.vary = headersOut.vary ? `${headersOut.vary}, Accept-Encoding` : 'Accept-Encoding';
        } else {
          delete headersOut['content-encoding'];
        }
        headersOut['content-length'] = String(body.length);
        const cachedValue = {
          statusCode: up.statusCode || 502,
          headers: headersOut,
          body,
          encoding: useEnc,
        };
        if ((up.statusCode || 0) === 200) rememberBundle(cacheKey, cachedValue);
        res.writeHead(cachedValue.statusCode, headersOut);
        res.end(body);
        logLine(
          `  done ${cachedValue.statusCode} ${Date.now() - started}ms cache=0 enc=${useEnc || '-'} bytes=${body.length} GET ${requestPath(req.url)}`
        );
      });
    }
  );
  upstream.on('error', () => {
    if (!res.headersSent) {
      res.writeHead(503, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          success: false,
          error: 'Expo Metro is not running. Start mobile_app with npm start.',
        })
      );
    } else {
      res.end();
    }
  });
  upstream.end();
}

function isWebsiteAsset(req) {
  if (req.method !== 'GET' && req.method !== 'HEAD') return false;
  const pathName = requestPath(req.url);
  return pathName.startsWith('/static/') || pathName.startsWith('/media/');
}

function rememberAsset(key, value) {
  if (assetCache.has(key)) assetCache.delete(key);
  assetCache.set(key, value);
  while (assetCache.size > ASSET_CACHE_LIMIT) {
    const oldest = assetCache.keys().next().value;
    assetCache.delete(oldest);
  }
}

function cachedAsset(key) {
  const hit = assetCache.get(key);
  if (!hit) return null;
  if (Date.now() - hit.storedAt > ASSET_CACHE_TTL_MS) {
    assetCache.delete(key);
    return null;
  }
  return hit;
}

function proxyHttp(req, res) {
  if (requestPath(req.url) === '/status') {
    logLine(
      `${req.method} ${req.url} -> status-probe ua=${req.headers['user-agent'] || '-'}`
    );
    handlePackagerStatus(req, res);
    return;
  }
  if (isBundleRequest(req)) {
    proxyBundle(req, res);
    return;
  }

  const port = targetPort(req);
  const headers = { ...req.headers, host: req.headers.host || `127.0.0.1:${port}` };
  if (port === METRO_PORT || port === DJANGO_PORT) {
    // Ask Django / Metro for identity bytes, then compress once at the mux.
    headers['accept-encoding'] = 'identity';
  }
  const started = Date.now();
  const assetKey = `${req.method} ${req.url}::${clientEncoding(req) || 'identity'}`;
  if (port === DJANGO_PORT && isWebsiteAsset(req)) {
    const hit = cachedAsset(assetKey);
    if (hit) {
      res.writeHead(hit.statusCode, hit.headers);
      if (req.method === 'HEAD') res.end();
      else res.end(hit.body);
      logLine(
        `  done ${hit.statusCode} ${Date.now() - started}ms cache=1 enc=${hit.encoding || '-'} bytes=${hit.body.length} ${req.method} ${requestPath(req.url)}`
      );
      return;
    }
  }
  logLine(
    `${req.method} ${req.url} -> :${port} ua=${req.headers['user-agent'] || '-'} expo=${req.headers['expo-platform'] || '-'} accept=${req.headers.accept || '-'}`
  );
  const upstream = http.request(
    {
      hostname: '127.0.0.1',
      port,
      path: req.url,
      method: req.method,
      headers,
    },
    (up) => {
      const headersOut = { ...up.headers };
      const canCompress =
        req.method !== 'HEAD' &&
        (up.statusCode || 0) >= 200 &&
        (up.statusCode || 0) !== 204 &&
        (up.statusCode || 0) !== 304 &&
        isCompressible(headersOut['content-type']) &&
        !headersOut['content-encoding'];
      const encoding = canCompress ? clientEncoding(req) : '';
      const cacheAsset =
        port === DJANGO_PORT &&
        isWebsiteAsset(req) &&
        (up.statusCode || 0) === 200;

      if (cacheAsset || encoding) {
        const chunks = [];
        up.on('data', (chunk) => chunks.push(chunk));
        up.on('end', () => {
          const raw = Buffer.concat(chunks);
          const body = encoding ? compressBuffer(raw, encoding) : raw;
          if (encoding) {
            delete headersOut['content-length'];
            headersOut['content-encoding'] = encoding;
            headersOut.vary = headersOut.vary ? `${headersOut.vary}, Accept-Encoding` : 'Accept-Encoding';
          }
          headersOut['content-length'] = String(body.length);
          if (cacheAsset && raw.length <= ASSET_CACHE_MAX_BYTES) {
            rememberAsset(assetKey, {
              statusCode: up.statusCode || 200,
              headers: { ...headersOut },
              body,
              encoding,
              storedAt: Date.now(),
            });
          }
          res.writeHead(up.statusCode || 502, headersOut);
          res.end(req.method === 'HEAD' ? undefined : body);
          logLine(
            `  done ${up.statusCode || 0} ${Date.now() - started}ms cache=0 enc=${encoding || '-'} bytes=${body.length} ${req.method} ${requestPath(req.url)}`
          );
        });
        return;
      }

      res.writeHead(up.statusCode || 502, headersOut);
      res.on('finish', () => {
        logLine(
          `  done ${up.statusCode || 0} ${Date.now() - started}ms enc=${encoding || '-'} ${req.method} ${requestPath(req.url)}`
        );
      });
      up.pipe(res);
    }
  );
  upstream.on('error', () => {
    if (!res.headersSent) {
      const missingMetro = port === METRO_PORT;
      res.writeHead(missingMetro ? 503 : 502, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          success: false,
          error: missingMetro
            ? 'Expo Metro is not running. Start mobile_app with npm start.'
            : 'BAGNOS server is not reachable.',
        })
      );
    } else {
      res.end();
    }
  });
  req.pipe(upstream);
}

function proxyUpgrade(req, socket, head) {
  const port = targetPort(req);
  const upstream = net.connect(port, '127.0.0.1', () => {
    const lines = [`${req.method} ${req.url} HTTP/1.1`];
    for (const [key, value] of Object.entries(req.headers)) {
      if (value === undefined) continue;
      lines.push(`${key}: ${Array.isArray(value) ? value.join(', ') : value}`);
    }
    upstream.write(lines.join('\r\n') + '\r\n\r\n');
    if (head && head.length) upstream.write(head);
    socket.pipe(upstream);
    upstream.pipe(socket);
  });
  upstream.on('error', () => socket.destroy());
  socket.on('error', () => upstream.destroy());
}

function prewarmBundle() {
  const warmPath =
    '/node_modules/expo/AppEntry.bundle?platform=android&dev=true&hot=false&lazy=true&transform.engine=hermes&transform.bytecode=1&transform.routerRoot=app&unstable_transformProfile=hermes-stable';
  for (const encoding of ['gzip', 'br']) {
    const req = http.get(
      {
        hostname: '127.0.0.1',
        port: LISTEN_PORT,
        path: warmPath,
        headers: {
          Accept: 'multipart/mixed',
          'Accept-Encoding': encoding,
          'User-Agent': 'mux-prewarm',
        },
      },
      (up) => {
        up.resume();
        logLine(`prewarm cache enc=${encoding} status=${up.statusCode || 0}`);
      }
    );
    req.on('error', () => {
      logLine(`prewarm cache enc=${encoding} skipped`);
    });
  }
}

const server = http.createServer(proxyHttp);
server.on('upgrade', proxyUpgrade);
server.listen(LISTEN_PORT, LISTEN_HOST, () => {
  console.log(
    `Funnel mux http://${LISTEN_HOST}:${LISTEN_PORT} -> django:${DJANGO_PORT} expo:${METRO_PORT}`
  );
  prewarmBundle();
});
