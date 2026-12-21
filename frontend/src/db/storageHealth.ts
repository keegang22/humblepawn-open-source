/** Storage persistence, quota inspection, and Cache Storage helper for downloadable browser engine weights. */

const PERSIST_REQUESTED_META_KEY = 'persistentStorageRequested';
const WEIGHTS_CACHE_NAME = 'chess4-engine-weights-v1';

export interface StorageHealthReport {
  persisted: boolean | null;
  usageBytes: number | null;
  quotaBytes: number | null;
  isWebKitNonStandalone: boolean;
}

/**
 * Detect non-standalone WebKit/Safari sessions subject to 7-day ITP eviction.
 */
export function isNonStandaloneWebKit(): boolean {
  if (typeof window === 'undefined' || typeof navigator === 'undefined') {
    return false;
  }
  const ua = navigator.userAgent;
  const isWebKit =
    /AppleWebKit/i.test(ua) &&
    !/Chrome|CriOS|Edg|EdgiOS|OPR|Firefox|FxiOS/i.test(ua);
  if (!isWebKit) return false;

  const isStandaloneDisplay = window.matchMedia?.('(display-mode: standalone)').matches ?? false;
  const isNavigatorStandalone =
    Boolean((navigator as Navigator & { standalone?: boolean }).standalone);
  return !isStandaloneDisplay && !isNavigatorStandalone;
}

/**
 * Call navigator.storage.persist() inside a user gesture upon the first game import.
 * Never call on initial page load (Firefox rejects non-gesture prompts).
 */
export async function requestPersistentStorageOnFirstImport(): Promise<boolean> {
  try {
    const { db } = await import('./schema');
    const existing = await db.syncMeta.get(PERSIST_REQUESTED_META_KEY);
    if (existing?.value === 'true') {
      return Boolean(await navigator.storage?.persisted?.());
    }

    let granted = false;
    if (navigator.storage?.persist) {
      granted = await navigator.storage.persist();
    }

    await db.syncMeta.put({
      key: PERSIST_REQUESTED_META_KEY,
      value: 'true',
      updatedAt: new Date().toISOString(),
    });
    return granted;
  } catch {
    return false;
  }
}

export async function getStorageHealth(): Promise<StorageHealthReport> {
  let persisted: boolean | null = null;
  let usageBytes: number | null = null;
  let quotaBytes: number | null = null;

  try {
    if (navigator.storage?.persisted) {
      persisted = await navigator.storage.persisted();
    }
    if (navigator.storage?.estimate) {
      const est = await navigator.storage.estimate();
      usageBytes = typeof est.usage === 'number' ? est.usage : null;
      quotaBytes = typeof est.quota === 'number' ? est.quota : null;
    }
  } catch {
    // Storage APIs unavailable in restricted contexts
  }

  return {
    persisted,
    usageBytes,
    quotaBytes,
    isWebKitNonStandalone: isNonStandaloneWebKit(),
  };
}

/**
 * Store re-downloadable binary weights (Maia-3 ONNX, Stockfish WASM) strictly
 * in the browser Cache Storage API, never in IndexedDB.
 */
export async function openWeightsCache(): Promise<Cache | null> {
  if (typeof window === 'undefined' || !('caches' in window)) return null;
  return window.caches.open(WEIGHTS_CACHE_NAME);
}

export function formatBytes(bytes: number | null): string {
  if (bytes === null || !Number.isFinite(bytes)) return 'Unavailable';
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = bytes / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value.toFixed(1)} ${units[idx]}`;
}
