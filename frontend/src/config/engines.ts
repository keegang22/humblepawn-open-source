// Centralized configuration for R2-hosted browser chess engine assets.
// Zero personal or tracking identifiers are stored here or in localStorage/Cache API.

import type { StockfishTierChoice } from "../engines/manifest.ts";

const DEFAULT_ENGINE_CDN_BASE_URL = "https://assets.humblepawn.org";
export const ENGINE_CACHE_PREFIX = "humblepawn-engines-v";
export const HEAVY_TIER_THRESHOLD_BYTES = 25 * 1024 * 1024;
const ENGINE_PREFS_STORAGE_KEY = "humblepawn_engine_prefs_v1";

function readViteEngineCdnBaseUrl(): string | undefined {
  try {
    const meta = import.meta as ImportMeta & { env?: Record<string, string | undefined> };
    return meta.env?.VITE_ENGINE_CDN_BASE_URL;
  } catch {
    return undefined;
  }
}

function normalizeCdnBaseUrl(rawUrl: string | undefined): string {
  const trimmed = (rawUrl ?? "").trim();
  const base = trimmed.length > 0 ? trimmed : DEFAULT_ENGINE_CDN_BASE_URL;
  return base.replace(/\/+$/, "");
}

export const ENGINE_CDN_BASE_URL = normalizeCdnBaseUrl(readViteEngineCdnBaseUrl());
export const ENGINE_MANIFEST_URL = `${ENGINE_CDN_BASE_URL}/engines/manifest.json`;

/**
 * Where to download an engine file from. The local launcher (port 8000 on this computer)
 * relays it, because the asset host does not allow that origin.
 */
export function engineDownloadUrl(url: string): string {
  const page = typeof window !== "undefined" ? window.location : undefined;
  const launcher = !!page && page.port === "8000" && ["127.0.0.1", "localhost", "[::1]"].includes(page.hostname);
  return launcher && url.startsWith(`${ENGINE_CDN_BASE_URL}/engines/`)
    ? `/engine-assets${url.slice(ENGINE_CDN_BASE_URL.length)}`
    : url;
}

export function getEngineCacheName(manifestVersion: string): string {
  return `${ENGINE_CACHE_PREFIX}${manifestVersion}`;
}

export interface EnginePreferences {
  stockfishTier: StockfishTierChoice;
  /** Explicit user opt-in required before downloading any tier larger than 25 MB. */
  allowHeavyDownloads: boolean;
}

const DEFAULT_ENGINE_PREFERENCES: EnginePreferences = {
  stockfishTier: "lite",
  allowHeavyDownloads: false,
};

type EnginePreferencesListener = (prefs: EnginePreferences) => void;
const prefListeners = new Set<EnginePreferencesListener>();

function sanitizeEnginePreferences(parsed: Partial<EnginePreferences>): EnginePreferences {
  const stockfishTier: StockfishTierChoice =
    parsed.stockfishTier === "full" ? "full" : "lite";
  return {
    stockfishTier,
    allowHeavyDownloads: parsed.allowHeavyDownloads === true,
  };
}

export function loadEnginePreferences(): EnginePreferences {
  if (typeof window === "undefined") {
    return { ...DEFAULT_ENGINE_PREFERENCES };
  }
  try {
    const raw = window.localStorage.getItem(ENGINE_PREFS_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_ENGINE_PREFERENCES };
    return sanitizeEnginePreferences(JSON.parse(raw) as Partial<EnginePreferences>);
  } catch {
    return { ...DEFAULT_ENGINE_PREFERENCES };
  }
}

export function saveEnginePreferences(prefs: EnginePreferences): void {
  const clean = sanitizeEnginePreferences(prefs);
  if (typeof window !== "undefined") {
    try {
      window.localStorage.setItem(ENGINE_PREFS_STORAGE_KEY, JSON.stringify(clean));
    } catch {
      // Ignore storage access errors (e.g., private browsing quota denial).
    }
  }
  for (const listener of prefListeners) {
    listener(clean);
  }
}

export function subscribeEnginePreferences(listener: EnginePreferencesListener): () => void {
  prefListeners.add(listener);
  const handleStorage = (event: StorageEvent) => {
    if (event.key === ENGINE_PREFS_STORAGE_KEY || event.key === null) {
      listener(loadEnginePreferences());
    }
  };
  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("storage", handleStorage);
  }
  return () => {
    prefListeners.delete(listener);
    if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
      window.removeEventListener("storage", handleStorage);
    }
  };
}
