#!/usr/bin/env node
/**
 * Prepares native branding assets before `eas build` / `expo prebuild`.
 *   - Launcher icon, Android adaptive foreground, favicon, and splash
 *     are generated from assets/app-logo.png (Bagnos MPC seal).
 *   - Kiosk config → System name → assets/generated-brand-meta.json
 *     (read by app.config.js for expo.name), fetched from
 *     GET /api/mobile/store-info/.
 *
 * EAS runs this via eas-build-post-install. Name sync is non-fatal;
 * icon generation still runs from the local logo.
 *
 * API base URL (first match wins):
 *   - STORE_API_BASE_URL env
 *   - --local  → LOCAL_IP from config.js
 *   - otherwise → PRODUCTION_URL from config.js
 */

import { writeFileSync, readFileSync, mkdirSync, existsSync } from 'fs';
import { dirname, join } from 'path';
import { fileURLToPath } from 'url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const mobileRoot = join(__dirname, '..');
const assetsDir = join(mobileRoot, 'assets');
const localLogoPath = join(assetsDir, 'app-logo.png');

function readUrlsFromConfig() {
  const text = readFileSync(join(mobileRoot, 'config.js'), 'utf8');
  const prod = text.match(/const\s+PRODUCTION_URL\s*=\s*['"]([^'"]+)['"]/);
  const local = text.match(/const\s+LOCAL_IP\s*=\s*['"]([^'"]+)['"]/);
  return {
    prodUrl: prod?.[1]?.trim().replace(/\/+$/, ''),
    localUrl: local?.[1]?.trim().replace(/\/+$/, ''),
  };
}

async function fetchStore(apiBase) {
  const url = `${apiBase.replace(/\/+$/, '')}/api/mobile/store-info/`;
  const res = await fetch(url, { headers: { Accept: 'application/json' } });
  if (!res.ok) throw new Error(`store-info HTTP ${res.status}`);
  return res.json();
}

async function loadSharp() {
  const { default: sharp } = await import('sharp');
  return sharp;
}

async function resizeLogo(sharp, raw, size) {
  return sharp(raw)
    .resize(size, size, {
      fit: 'contain',
      background: { r: 0, g: 0, b: 0, alpha: 0 },
      kernel: 'lanczos3',
    })
    .png()
    .toBuffer();
}

async function squareOnBackground(sharp, logoBuf, canvas, background) {
  return sharp({
    create: {
      width: canvas,
      height: canvas,
      channels: 4,
      background,
    },
  })
    .composite([{ input: logoBuf, gravity: 'center' }])
    .png()
    .toBuffer();
}

async function writeBrandAssets(raw) {
  const sharp = await loadSharp();
  const white = { r: 255, g: 255, b: 255, alpha: 1 };
  const clear = { r: 0, g: 0, b: 0, alpha: 0 };

  // iOS / legacy launcher: opaque white square, seal nearly filling the canvas.
  const iconLogo = await resizeLogo(sharp, raw, 960);
  const iconPng = await sharp(await squareOnBackground(sharp, iconLogo, 1024, white))
    .flatten({ background: '#ffffff' })
    .removeAlpha()
    .png()
    .toBuffer();
  writeFileSync(join(assetsDir, 'icon.png'), iconPng);
  writeFileSync(join(assetsDir, 'favicon.png'), iconPng);

  // Android adaptive foreground: keep the full seal inside the 66% safe zone
  // so launcher masks do not crop the ring text.
  const adaptiveLogo = await resizeLogo(sharp, raw, Math.round(1024 * 0.66));
  const adaptivePng = await squareOnBackground(sharp, adaptiveLogo, 1024, clear);
  writeFileSync(join(assetsDir, 'adaptive-icon.png'), adaptivePng);

  const splashLogo = await resizeLogo(sharp, raw, 560);
  const splashPng = await sharp({
    create: {
      width: 1284,
      height: 2778,
      channels: 4,
      background: white,
    },
  })
    .composite([{ input: splashLogo, gravity: 'center' }])
    .flatten({ background: '#ffffff' })
    .removeAlpha()
    .png()
    .toBuffer();
  writeFileSync(join(assetsDir, 'splash.png'), splashPng);

  console.log('[sync-brand] Wrote icon.png, adaptive-icon.png, favicon.png, splash.png from assets/app-logo.png');
}

async function syncSystemName() {
  const { prodUrl, localUrl } = readUrlsFromConfig();
  const useLocal = process.argv.includes('--local');
  const apiBase =
    process.env.STORE_API_BASE_URL?.trim().replace(/\/+$/, '') ||
    (useLocal ? localUrl : prodUrl) ||
    prodUrl ||
    localUrl;

  if (!apiBase) {
    console.warn('[sync-brand] No API base URL — app name unchanged.');
    return;
  }

  console.log(`[sync-brand] Store info: ${apiBase}/api/mobile/store-info/`);
  const data = await fetchStore(apiBase);
  const systemName = (data?.store?.system_name || '').trim();
  writeFileSync(
    join(assetsDir, 'generated-brand-meta.json'),
    `${JSON.stringify({ system_name: systemName }, null, 2)}\n`,
    'utf8',
  );
  console.log(
    `[sync-brand] Wrote generated-brand-meta.json (system name: ${systemName || '(empty)'})`,
  );
}

async function main() {
  mkdirSync(assetsDir, { recursive: true });

  if (!existsSync(localLogoPath)) {
    throw new Error('Missing assets/app-logo.png — cannot build the app icon.');
  }

  const raw = readFileSync(localLogoPath);
  await writeBrandAssets(raw);

  try {
    await syncSystemName();
  } catch (err) {
    console.warn('[sync-brand] App name sync skipped:', err?.message || err);
  }
}

main().catch((err) => {
  console.warn('[sync-brand] Failed:', err?.message || err);
  process.exit(1);
});
