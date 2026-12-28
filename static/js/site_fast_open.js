/**
 * site_fast_open.js
 * -----------------
 * Browser helper so any computer opening BAGNOS can:
 *  - warm the Funnel connection with a DB-free /ping/
 *  - remember boot branding
 *  - prefetch the next page assets after login is shown
 */
(function () {
  'use strict';

  var PING_PATH = '/ping/';
  var BOOT_PATH = '/site-boot/';
  var BOOT_KEY = 'bagnosSiteBootCache';
  var LAST_PING_KEY = 'bagnosSiteLastPing';
  var RECENT_MS = 20000;

  function recentlyPinged() {
    try {
      var last = Number(sessionStorage.getItem(LAST_PING_KEY) || 0);
      return last && Date.now() - last < RECENT_MS;
    } catch (e) {
      return false;
    }
  }

  function rememberPing() {
    try {
      sessionStorage.setItem(LAST_PING_KEY, String(Date.now()));
    } catch (e) {}
  }

  function rememberBoot(data) {
    if (!data || typeof data !== 'object') return;
    try {
      localStorage.setItem(BOOT_KEY, JSON.stringify({
        at: Date.now(),
        system_name: data.system_name || '',
        store_name: data.store_name || '',
        logo_url: data.logo_url || '',
        public_url: data.public_url || '',
      }));
    } catch (e) {}
  }

  function fetchJson(path) {
    return fetch(path, {
      method: 'GET',
      credentials: 'same-origin',
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    }).then(function (response) {
      if (!response.ok) throw new Error('HTTP ' + response.status);
      return response.json();
    });
  }

  function warmup() {
    if (recentlyPinged()) return;
    fetchJson(PING_PATH)
      .then(function (data) {
        rememberPing();
        rememberBoot(data);
        if (!data || !data.logo_url) {
          return fetchJson(BOOT_PATH).then(rememberBoot);
        }
      })
      .catch(function () {
        fetchJson(BOOT_PATH).then(rememberBoot).catch(function () {});
      });
  }

  function prefetchLogo() {
    var img = document.getElementById('storeLogo');
    var href = img && (img.currentSrc || img.src);
    if (!href) return;
    try {
      var link = document.createElement('link');
      link.rel = 'prefetch';
      link.href = href;
      link.as = 'image';
      document.head.appendChild(link);
    } catch (e) {}
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () {
      warmup();
      prefetchLogo();
    });
  } else {
    warmup();
    prefetchLogo();
  }
})();
