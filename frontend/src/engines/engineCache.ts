// Persistent versioned browser Cache API manager for R2-hosted chess engine binaries.

import {
  ENGINE_CACHE_PREFIX,
  ENGINE_MANIFEST_URL,
  HEAVY_TIER_THRESHOLD_BYTES,
  getEngineCacheName,
  engineDownloadUrl,
} from "../config/engines.ts";
import {
  fetchEngineManifest,
  formatMegabytes,
  getEngineTierEntry,
  isHeavyEngineTier,
  listManifestTiers,
  type EngineAssetEntry,
  type EngineAssetRole,
  type EngineManifest,
  type EngineTierEntry,
  type EngineTierId,
} from "./manifest.ts";

const STORAGE_SAFETY_HEADROOM_BYTES = 16 * 1024 * 1024;
const SHA256_HEADER = "X-HumblePawn-Sha256";
const TIER_HEADER = "X-HumblePawn-Tier";

type EngineDownloadPhase = "downloading" | "verifying" | "cached" | "error";

export interface EngineDownloadProgress {
  tierId: EngineTierId;
  label: string;
  fileName: string;
  loadedBytes: number;
  totalBytes: number;
  percent: number;
  phase: EngineDownloadPhase;
  error?: string;
}

export interface StorageQuotaInfo {
  available: boolean;
  quotaBytes: number | null;
  usageBytes: number | null;
  freeBytes: number | null;
}

interface TierCacheStatus {
  tierId: EngineTierId;
  label: string;
  cached: boolean;
  cachedBytes: number;
  totalBytes: number;
  missingAssets: string[];
  desktopOnlyWarning: boolean;
  requiresCrossOriginIsolation: boolean;
}

export interface CachedEngineStatusReport {
  manifestVersion: string | null;
  cacheName: string | null;
  totalCachedBytes: number;
  quota: StorageQuotaInfo;
  tiers: Partial<Record<EngineTierId, TierCacheStatus>>;
}

export interface CacheManagerDeps {
  cacheStorage?: CacheStorage;
  fetchImpl?: typeof fetch;
  cryptoSubtle?: SubtleCrypto;
  estimateStorage?: () => Promise<{ quota?: number; usage?: number }>;
  manifestUrl?: string;
}

export class ChecksumMismatchError extends Error {
  constructor(fileName: string, expected: string, actual: string) {
    super(
      `Integrity check failed for ${fileName} (expected SHA-256 ${expected.slice(0, 12)}..., got ${actual.slice(0, 12)}...). Please download the asset again.`,
    );
    this.name = "ChecksumMismatchError";
  }
}

export class InsufficientStorageError extends Error {
  constructor(requiredBytes: number, freeBytes: number) {
    super(
      `Not enough browser storage for this engine download: needs about ${formatMegabytes(requiredBytes)}, but only ${formatMegabytes(freeBytes)} is available. Free up space or use a smaller tier.`,
    );
    this.name = "InsufficientStorageError";
  }
}

export class HeavyDownloadOptInRequiredError extends Error {
  constructor(tier: EngineTierEntry) {
    super(
      `${tier.label} (${formatMegabytes(tier.totalBytes)}) requires explicit confirmation before downloading. Open Settings → Engine Quality & Offline Cache to download it.`,
    );
    this.name = "HeavyDownloadOptInRequiredError";
  }
}

// Lightweight in-memory progress bus so Analysis and Play AI banners mirror live downloads.
type DownloadListener = (active: EngineDownloadProgress[]) => void;
const activeDownloads = new Map<EngineTierId, EngineDownloadProgress>();
const downloadListeners = new Set<DownloadListener>();

function emitDownloadSnapshot(): void {
  const snapshot = Array.from(activeDownloads.values());
  for (const listener of downloadListeners) {
    listener(snapshot);
  }
}

function updateActiveDownload(progress: EngineDownloadProgress): void {
  activeDownloads.set(progress.tierId, progress);
  emitDownloadSnapshot();
}

export function clearDownloadBanner(tierId?: EngineTierId): void {
  if (tierId) {
    activeDownloads.delete(tierId);
  } else {
    activeDownloads.clear();
  }
  emitDownloadSnapshot();
}

export function publishEngineDownloadError(
  tierId: EngineTierId,
  label: string,
  error: string,
  fileName = "manifest.json",
): void {
  updateActiveDownload({
    tierId,
    label,
    fileName,
    loadedBytes: 0,
    totalBytes: 0,
    percent: 0,
    phase: "error",
    error,
  });
}

function getActiveEngineDownloads(): EngineDownloadProgress[] {
  return Array.from(activeDownloads.values());
}

export function subscribeEngineDownloads(listener: DownloadListener): () => void {
  downloadListeners.add(listener);
  listener(getActiveEngineDownloads());
  return () => {
    downloadListeners.delete(listener);
  };
}

let cachedManifest: EngineManifest | null = null;
let cachedManifestUrl: string | null = null;

function resolveCacheStorage(deps?: CacheManagerDeps): CacheStorage {
  const cs = deps?.cacheStorage ?? globalThis.caches;
  if (!cs) {
    throw new Error(
      "Browser Cache API is unavailable in this context. Use HTTPS or localhost in a modern browser.",
    );
  }
  return cs;
}

function resolveCryptoSubtle(deps?: CacheManagerDeps): SubtleCrypto {
  const subtle = deps?.cryptoSubtle ?? globalThis.crypto?.subtle;
  if (!subtle) {
    throw new Error(
      "Web Crypto SHA-256 verification is unavailable in this browser context.",
    );
  }
  return subtle;
}

function toHex(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let out = "";
  for (let i = 0; i < bytes.length; i += 1) {
    out += bytes[i].toString(16).padStart(2, "0");
  }
  return out;
}

export async function computeSha256Hex(
  buffer: ArrayBuffer,
  cryptoSubtle?: SubtleCrypto,
): Promise<string> {
  const subtle = cryptoSubtle ?? resolveCryptoSubtle();
  const digest = await subtle.digest("SHA-256", buffer);
  return toHex(digest);
}

/**
 * Remove all stale humblepawn-engines-v* caches that do not match the active manifestVersion.
 */
export async function cleanupOldEngineCaches(
  currentManifestVersion: string,
  cacheStorage?: CacheStorage,
): Promise<string[]> {
  const cs = cacheStorage ?? globalThis.caches;
  if (!cs) return [];
  const activeName = getEngineCacheName(currentManifestVersion);
  const keys = await cs.keys();
  const deleted: string[] = [];
  for (const key of keys) {
    if (key.startsWith(ENGINE_CACHE_PREFIX) && key !== activeName) {
      const removed = await cs.delete(key);
      if (removed) deleted.push(key);
    }
  }
  return deleted;
}

/** Free browser storage held by files that the active manifest no longer lists. */
export async function removeUnlistedAssets(
  manifest: EngineManifest,
  cacheStorage?: CacheStorage,
): Promise<number> {
  const cs = cacheStorage ?? globalThis.caches;
  if (!cs) return 0;
  const cache = await cs.open(getEngineCacheName(manifest.manifestVersion));
  const listed = new Set(
    listManifestTiers(manifest).flatMap((tier) => tier.assets.map((asset) => new URL(asset.url).href)),
  );
  let removed = 0;
  for (const request of await cache.keys()) {
    if (!listed.has(request.url) && (await cache.delete(request))) removed += 1;
  }
  return removed;
}

export async function estimateStorageQuota(deps?: CacheManagerDeps): Promise<StorageQuotaInfo> {
  try {
    const estimator =
      deps?.estimateStorage ??
      (typeof navigator !== "undefined" && navigator.storage?.estimate
        ? () => navigator.storage.estimate()
        : undefined);
    if (!estimator) {
      return { available: false, quotaBytes: null, usageBytes: null, freeBytes: null };
    }
    const estimate = await estimator();
    const quotaBytes =
      typeof estimate.quota === "number" && Number.isFinite(estimate.quota)
        ? estimate.quota
        : null;
    const usageBytes =
      typeof estimate.usage === "number" && Number.isFinite(estimate.usage)
        ? estimate.usage
        : null;
    const freeBytes =
      quotaBytes !== null && usageBytes !== null ? Math.max(0, quotaBytes - usageBytes) : null;
    return {
      available: freeBytes !== null,
      quotaBytes,
      usageBytes,
      freeBytes,
    };
  } catch {
    return { available: false, quotaBytes: null, usageBytes: null, freeBytes: null };
  }
}

/** Already loaded for this CDN, without a network request or cache invalidation. */
export function currentEngineManifest(): EngineManifest | null {
  return cachedManifestUrl === ENGINE_MANIFEST_URL ? cachedManifest : null;
}

export async function loadActiveEngineManifest(options?: {
  forceRefresh?: boolean;
  signal?: AbortSignal;
  deps?: CacheManagerDeps;
}): Promise<EngineManifest> {
  const url = options?.deps?.manifestUrl ?? ENGINE_MANIFEST_URL;
  if (!options?.forceRefresh && cachedManifest && cachedManifestUrl === url) {
    return cachedManifest;
  }
  const manifest = await fetchEngineManifest(url, {
    fetchImpl: options?.deps?.fetchImpl,
    signal: options?.signal,
  });
  cachedManifest = manifest;
  cachedManifestUrl = url;
  await cleanupOldEngineCaches(manifest.manifestVersion, options?.deps?.cacheStorage);
  await removeUnlistedAssets(manifest, options?.deps?.cacheStorage);
  return manifest;
}

export function resetCachedManifestForTests(): void {
  cachedManifest = null;
  cachedManifestUrl = null;
  activeDownloads.clear();
}

async function streamDownloadBytes(
  url: string,
  expectedBytes: number,
  onLoadedDelta: (loadedSoFar: number, totalForFile: number) => void,
  fetchImpl: typeof fetch,
  signal?: AbortSignal,
): Promise<ArrayBuffer> {
  const response = await fetchImpl(engineDownloadUrl(url), { mode: "cors", credentials: "omit", signal });
  if (!response.ok) {
    throw new Error(
      `Failed to download engine asset (${response.status} ${response.statusText}) from ${url}.`,
    );
  }

  const headerLengthRaw = response.headers.get("Content-Length");
  const headerLength = headerLengthRaw ? Number.parseInt(headerLengthRaw, 10) : Number.NaN;
  const totalForFile =
    Number.isFinite(headerLength) && headerLength > 0 ? headerLength : expectedBytes;

  if (!response.body || typeof response.body.getReader !== "function") {
    const buffer = await response.arrayBuffer();
    onLoadedDelta(buffer.byteLength, Math.max(totalForFile, buffer.byteLength));
    return buffer;
  }

  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let loaded = 0;

  try {
    for (;;) {
      if (signal?.aborted) {
        await reader.cancel().catch(() => undefined);
        throw new DOMException("Download aborted by user.", "AbortError");
      }
      const { done, value } = await reader.read();
      if (done) break;
      if (value && value.byteLength > 0) {
        chunks.push(value);
        loaded += value.byteLength;
        onLoadedDelta(loaded, Math.max(totalForFile, loaded));
      }
    }
  } catch (err) {
    await reader.cancel().catch(() => undefined);
    throw err;
  } finally {
    reader.releaseLock();
  }

  const merged = new Uint8Array(loaded);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return merged.buffer;
}

async function readVerifiedAsset(
  cache: Cache,
  asset: EngineAssetEntry,
  subtle?: SubtleCrypto,
): Promise<ArrayBuffer | null> {
  const hit = await cache.match(asset.url);
  if (!hit) return null;
  const storedHash = hit.headers.get(SHA256_HEADER)?.toLowerCase();
  if (storedHash !== undefined && storedHash !== asset.sha256) {
    await cache.delete(asset.url);
    throw new ChecksumMismatchError(asset.fileName, asset.sha256, storedHash);
  }

  // Headers are advisory. Return the exact bytes hashed here, never a second cache read.
  const buffer = await hit.arrayBuffer();
  const actualHash = await computeSha256Hex(buffer, subtle);
  if (actualHash !== asset.sha256) {
    await cache.delete(asset.url);
    throw new ChecksumMismatchError(asset.fileName, asset.sha256, actualHash);
  }
  return buffer;
}

export interface EnsureEngineCachedResult {
  tier: EngineTierEntry;
  manifest: EngineManifest;
  cacheName: string;
  fromCache: boolean;
  downloadedBytes: number;
}

/**
 * Ensure every asset for a manifest engine tier is downloaded, SHA-256 verified,
 * and persisted in the versioned Cache API namespace.
 */
export async function ensureEngineCached(
  tierId: EngineTierId,
  onProgress?: (progress: EngineDownloadProgress) => void,
  options?: {
    manifest?: EngineManifest;
    allowHeavyDownload?: boolean;
    signal?: AbortSignal;
    deps?: CacheManagerDeps;
  },
): Promise<EnsureEngineCachedResult> {
  const deps = options?.deps;
  const cacheStorage = resolveCacheStorage(deps);
  const fetchFn = deps?.fetchImpl ?? fetch;
  const subtle = resolveCryptoSubtle(deps);

  const manifest =
    options?.manifest ??
    (await loadActiveEngineManifest({ signal: options?.signal, deps }));
  await cleanupOldEngineCaches(manifest.manifestVersion, cacheStorage);

  const tier = getEngineTierEntry(manifest, tierId);
  const cacheName = getEngineCacheName(manifest.manifestVersion);
  const cache = await cacheStorage.open(cacheName);

  const missing: EngineAssetEntry[] = [];
  let alreadyCachedBytes = 0;
  for (const asset of tier.assets) {
    if (await readVerifiedAsset(cache, asset, subtle)) {
      alreadyCachedBytes += asset.bytes;
    } else {
      missing.push(asset);
    }
  }

  const report = (progress: EngineDownloadProgress) => {
    updateActiveDownload(progress);
    onProgress?.(progress);
  };

  if (missing.length === 0) {
    const doneProgress: EngineDownloadProgress = {
      tierId,
      label: tier.label,
      fileName: tier.assets[tier.assets.length - 1].fileName,
      loadedBytes: tier.totalBytes,
      totalBytes: tier.totalBytes,
      percent: 100,
      phase: "cached",
    };
    onProgress?.(doneProgress);
    clearDownloadBanner(tierId);
    return {
      tier,
      manifest,
      cacheName,
      fromCache: true,
      downloadedBytes: 0,
    };
  }

  const missingBytes = missing.reduce((sum, item) => sum + item.bytes, 0);
  if (isHeavyEngineTier(tier) && options?.allowHeavyDownload !== true) {
    throw new HeavyDownloadOptInRequiredError(tier);
  }

  if (tier.totalBytes > HEAVY_TIER_THRESHOLD_BYTES) {
    const quota = await estimateStorageQuota(deps);
    const neededWithHeadroom = missingBytes + STORAGE_SAFETY_HEADROOM_BYTES;
    if (quota.available && quota.freeBytes !== null && quota.freeBytes < neededWithHeadroom) {
      throw new InsufficientStorageError(neededWithHeadroom, quota.freeBytes);
    }
  }

  let completedBytes = alreadyCachedBytes;
  let downloadedBytes = 0;

  try {
    for (const asset of missing) {
      report({
        tierId,
        label: tier.label,
        fileName: asset.fileName,
        loadedBytes: completedBytes,
        totalBytes: tier.totalBytes,
        percent: Math.min(99, Math.round((completedBytes / tier.totalBytes) * 100)),
        phase: "downloading",
      });

      const buffer = await streamDownloadBytes(
        asset.url,
        asset.bytes,
        (fileLoaded) => {
          const aggregateLoaded = Math.min(tier.totalBytes, completedBytes + fileLoaded);
          report({
            tierId,
            label: tier.label,
            fileName: asset.fileName,
            loadedBytes: aggregateLoaded,
            totalBytes: tier.totalBytes,
            percent: Math.min(99, Math.round((aggregateLoaded / tier.totalBytes) * 100)),
            phase: "downloading",
          });
        },
        fetchFn,
        options?.signal,
      );

      report({
        tierId,
        label: tier.label,
        fileName: asset.fileName,
        loadedBytes: Math.min(tier.totalBytes, completedBytes + buffer.byteLength),
        totalBytes: tier.totalBytes,
        percent: Math.min(
          99,
          Math.round(((completedBytes + buffer.byteLength) / tier.totalBytes) * 100),
        ),
        phase: "verifying",
      });

      const actualHash = await computeSha256Hex(buffer, subtle);
      if (actualHash !== asset.sha256) {
        throw new ChecksumMismatchError(asset.fileName, asset.sha256, actualHash);
      }

      const headers = new Headers({
        "Content-Type": asset.contentType,
        "Content-Length": String(buffer.byteLength),
        [SHA256_HEADER]: asset.sha256,
        [TIER_HEADER]: tierId,
      });
      await cache.put(asset.url, new Response(buffer, { status: 200, headers }));
      completedBytes += asset.bytes;
      downloadedBytes += buffer.byteLength;
    }

    const doneProgress: EngineDownloadProgress = {
      tierId,
      label: tier.label,
      fileName: missing[missing.length - 1].fileName,
      loadedBytes: tier.totalBytes,
      totalBytes: tier.totalBytes,
      percent: 100,
      phase: "cached",
    };
    onProgress?.(doneProgress);
    clearDownloadBanner(tierId);

    return {
      tier,
      manifest,
      cacheName,
      fromCache: false,
      downloadedBytes,
    };
  } catch (err) {
    const message =
      err instanceof Error
        ? err.name === "AbortError"
          ? `Download canceled for ${tier.label}.`
          : err.message
        : `Failed to download ${tier.label}.`;
    report({
      tierId,
      label: tier.label,
      fileName: missing[0].fileName,
      loadedBytes: completedBytes,
      totalBytes: tier.totalBytes,
      percent: Math.min(99, Math.round((completedBytes / tier.totalBytes) * 100)),
      phase: "error",
      error: message,
    });
    throw err;
  }
}

export async function getCachedAssetBuffer(
  tierId: EngineTierId,
  role: EngineAssetRole,
  options?: { manifest?: EngineManifest; deps?: CacheManagerDeps },
): Promise<{ asset: EngineAssetEntry; buffer: ArrayBuffer } | null> {
  const deps = options?.deps;
  const cacheStorage = resolveCacheStorage(deps);
  const manifest = options?.manifest ?? (await loadActiveEngineManifest({ deps }));
  const tier = getEngineTierEntry(manifest, tierId);
  const asset = tier.assets.find((item) => item.role === role);
  if (!asset) return null;

  const cache = await cacheStorage.open(getEngineCacheName(manifest.manifestVersion));
  const buffer = await readVerifiedAsset(cache, asset, deps?.cryptoSubtle);
  return buffer === null ? null : { asset, buffer };
}

export async function getCachedEngineStatus(
  manifest?: EngineManifest | null,
  deps?: CacheManagerDeps,
): Promise<CachedEngineStatusReport> {
  const quota = await estimateStorageQuota(deps);
  const cs = deps?.cacheStorage ?? globalThis.caches;
  if (!cs) {
    return {
      manifestVersion: manifest?.manifestVersion ?? null,
      cacheName: null,
      totalCachedBytes: 0,
      quota,
      tiers: {},
    };
  }

  let resolvedManifest = manifest ?? cachedManifest;
  if (!resolvedManifest) {
    const keys = await cs.keys();
    const engineCaches = keys.filter((k) => k.startsWith(ENGINE_CACHE_PREFIX));
    let totalBytes = 0;
    for (const cacheKey of engineCaches) {
      const cache = await cs.open(cacheKey);
      const reqs = await cache.keys();
      for (const req of reqs) {
        const res = await cache.match(req);
        if (!res) continue;
        const len = Number.parseInt(res.headers.get("Content-Length") ?? "", 10);
        if (Number.isFinite(len) && len > 0) {
          totalBytes += len;
        } else {
          totalBytes += (await res.clone().arrayBuffer()).byteLength;
        }
      }
    }
    return {
      manifestVersion: null,
      cacheName: engineCaches[0] ?? null,
      totalCachedBytes: totalBytes,
      quota,
      tiers: {},
    };
  }

  const cacheName = getEngineCacheName(resolvedManifest.manifestVersion);
  const cache = await cs.open(cacheName);
  const tiers: Partial<Record<EngineTierId, TierCacheStatus>> = {};
  let totalCachedBytes = 0;

  for (const tier of listManifestTiers(resolvedManifest)) {
    let cachedBytes = 0;
    const missingAssets: string[] = [];
    for (const asset of tier.assets) {
      try {
        if (await readVerifiedAsset(cache, asset, deps?.cryptoSubtle)) {
          cachedBytes += asset.bytes;
          continue;
        }
      } catch (error) {
        // An evicted mismatch is missing. Storage and crypto failures must surface.
        if (!(error instanceof ChecksumMismatchError)) throw error;
      }
      missingAssets.push(asset.fileName);
    }
    totalCachedBytes += cachedBytes;
    tiers[tier.id] = {
      tierId: tier.id,
      label: tier.label,
      cached: missingAssets.length === 0,
      cachedBytes,
      totalBytes: tier.totalBytes,
      missingAssets,
      desktopOnlyWarning: tier.desktopOnlyWarning,
      requiresCrossOriginIsolation: tier.requiresCrossOriginIsolation,
    };
  }

  return {
    manifestVersion: resolvedManifest.manifestVersion,
    cacheName,
    totalCachedBytes,
    quota,
    tiers,
  };
}

export async function evictEngineTier(
  tierId: EngineTierId,
  manifest?: EngineManifest,
  deps?: CacheManagerDeps,
): Promise<number> {
  const cs = resolveCacheStorage(deps);
  const resolved = manifest ?? (await loadActiveEngineManifest({ deps }));
  const tier = getEngineTierEntry(resolved, tierId);
  const cache = await cs.open(getEngineCacheName(resolved.manifestVersion));
  let removedBytes = 0;
  for (const asset of tier.assets) {
    const deleted = await cache.delete(asset.url);
    if (deleted) removedBytes += asset.bytes;
  }
  return removedBytes;
}

export async function clearAllCachedEngines(deps?: CacheManagerDeps): Promise<string[]> {
  const cs = deps?.cacheStorage ?? globalThis.caches;
  if (!cs) return [];
  const keys = await cs.keys();
  const removed: string[] = [];
  for (const key of keys) {
    if (key.startsWith(ENGINE_CACHE_PREFIX)) {
      if (await cs.delete(key)) {
        removed.push(key);
      }
    }
  }
  return removed;
}
