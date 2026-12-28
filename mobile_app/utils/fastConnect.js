/**
 * Fast connection helpers for the direct BAGNOS HTTP API.
 * Thin wrapper around serverConnect so existing imports keep working.
 */
export {
  pingServer,
  pingServerUrl,
  FAST_PING_TIMEOUT_MS,
  FAST_REQUEST_TIMEOUT_MS,
  connectToFastestServer,
  warmupServerConnection,
  ensureServerReady,
  noteServerSuccess,
  noteServerFailure,
  getConnectState,
} from './serverConnect';
