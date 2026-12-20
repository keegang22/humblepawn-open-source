/** Settings panel for browser Stockfish/Maia-3 tier selection, >25 MB opt-in, SHA-256 downloads, and Cache API eviction. */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Download,
  HardDrive,
  Loader2,
  RefreshCw,
  Trash2,
} from "lucide-react";
import {
  loadEnginePreferences,
  saveEnginePreferences,
  type EnginePreferences,
} from "../config/engines";
import {
  clearAllCachedEngines,
  currentEngineManifest,
  ensureEngineCached,
  evictEngineTier,
  getCachedEngineStatus,
  loadActiveEngineManifest,
  subscribeEngineDownloads,
  type CachedEngineStatusReport,
  type EngineDownloadProgress,
} from "../engines/engineCache";
import {
  formatMegabytes,
  getEngineTierEntry,
  isHeavyEngineTier,
  resolveMaia3TierId,
  resolveStockfishTierId,
  type EngineManifest,
  type EngineTierId,
  type Maia3TierChoice,
  type StockfishTierChoice,
} from "../engines/manifest";

export function EngineCacheSettingsSection() {
  const [prefs, setPrefs] = useState<EnginePreferences>(() => loadEnginePreferences());
  const [manifest, setManifest] = useState<EngineManifest | null>(currentEngineManifest);
  const [manifestError, setManifestError] = useState<string | null>(null);
  const [status, setStatus] = useState<CachedEngineStatusReport | null>(null);
  const [downloads, setDownloads] = useState<Record<string, EngineDownloadProgress>>({});
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionMessage, setActionMessage] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  const isCrossOriginIsolated =
    typeof window !== "undefined" && window.crossOriginIsolated === true;

  const refreshCacheState = useCallback(async (forceRefresh = false) => {
    setRefreshing(true);
    setManifestError(null);
    let loadedManifest: EngineManifest | null = null;
    try {
      loadedManifest = forceRefresh ? await loadActiveEngineManifest({ forceRefresh }) : currentEngineManifest();
      setManifest(loadedManifest);
    } catch (err) {
      loadedManifest = currentEngineManifest();
      setManifest(loadedManifest);
      setManifestError(
        err instanceof Error
          ? err.message
          : "Engine manifest could not be reached from the CDN.",
      );
    }
    try {
      const report = await getCachedEngineStatus(loadedManifest);
      setStatus(report);
    } catch (error) {
      setStatus(null);
      setActionError(error instanceof Error ? error.message : "Could not inspect browser engine storage.");
    } finally {
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void refreshCacheState(false);
    const unsub = subscribeEngineDownloads((list) => {
      const map: Record<string, EngineDownloadProgress> = {};
      for (const item of list) {
        map[item.tierId] = item;
      }
      setDownloads(map);
    });
    return () => {
      unsub();
      abortRef.current?.abort();
    };
  }, [refreshCacheState]);

  const updatePrefs = (patch: Partial<EnginePreferences>) => {
    setPrefs((prev) => {
      const next = { ...prev, ...patch };
      saveEnginePreferences(next);
      return next;
    });
    setActionError(null);
    setActionMessage(null);
  };

  const selectedStockfishTierId = resolveStockfishTierId(
    prefs.stockfishTier,
    isCrossOriginIsolated,
  );
  const selectedMaiaTierId = (() => {
    try {
      return resolveMaia3TierId(prefs.maiaTier, manifest);
    } catch {
      // Fall back to lightweight 5M tier if the manifest is missing or omits the saved choice.
      return "maia3-5m" as const;
    }
  })();

  const has79mInManifest = Boolean(manifest?.maia3["maia3-79m"]);

  const handleDownloadTier = async (tierId: EngineTierId) => {
    if (!manifest) {
      setActionError("Load the engine manifest before downloading.");
      return;
    }
    const tier = getEngineTierEntry(manifest, tierId);
    const heavy = isHeavyEngineTier(tier);
    if (heavy && !prefs.allowHeavyDownloads) {
      setActionError(
        `Confirm large downloads (>25 MB) below before downloading ${tier.label} (${formatMegabytes(tier.totalBytes)}).`,
      );
      return;
    }

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setActionBusy(true);
    setActionError(null);
    setActionMessage(null);
    try {
      const result = await ensureEngineCached(tierId, undefined, {
        manifest,
        allowHeavyDownload: heavy ? prefs.allowHeavyDownloads : true,
        signal: controller.signal,
      });
      setActionMessage(
        result.fromCache
          ? `${result.tier.label} is already cached locally.`
          : `${result.tier.label} downloaded, SHA-256 verified, and cached locally.`,
      );
      const report = await getCachedEngineStatus(manifest);
      setStatus(report);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Engine download failed.");
    } finally {
      abortRef.current = null;
      setActionBusy(false);
    }
  };

  const handleEvictTier = async (tierId: EngineTierId) => {
    if (!manifest) return;
    setActionBusy(true);
    setActionError(null);
    setActionMessage(null);
    try {
      const removedBytes = await evictEngineTier(tierId, manifest);
      setStatus(await getCachedEngineStatus(manifest));
      setActionMessage(`Removed ${formatMegabytes(removedBytes)} from browser cache.`);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Could not remove cached tier.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleClearAll = async () => {
    abortRef.current?.abort();
    setActionBusy(true);
    setActionError(null);
    setActionMessage(null);
    try {
      const removed = await clearAllCachedEngines();
      setStatus(await getCachedEngineStatus(manifest));
      setActionMessage(
        removed.length > 0
          ? `Cleared ${removed.length} cached engine archive${removed.length === 1 ? "" : "s"}.`
          : "Engine cache is already empty.",
      );
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Could not clear engine cache.");
    } finally {
      setActionBusy(false);
    }
  };

  const renderTierRow = (tierId: EngineTierId, fallbackTitle: string) => {
    const tier = manifest
      ? (() => {
          try {
            return getEngineTierEntry(manifest, tierId);
          } catch {
            return null;
          }
        })()
      : null;
    const tierStatus = status?.tiers[tierId];
    const active = downloads[tierId];
    const isDownloading =
      active?.phase === "downloading" || active?.phase === "verifying";
    const isCached = Boolean(tierStatus?.cached);

    return (
      <div
        key={tierId}
        className="space-y-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-2.5 text-xs"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0">
            <div className="font-semibold text-slate-900 dark:text-slate-100">
              {tier?.label ?? fallbackTitle}
            </div>
            <div className="text-[11px] tabular-nums text-slate-600 dark:text-slate-400">
              {tier ? `${formatMegabytes(tier.totalBytes)} · ${tier.license}` : manifest ? "Unavailable in catalog" : "Catalog not loaded"}
              {tier?.requiresCrossOriginIsolation ? " · Multi-threaded" : ""}
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            {isCached ? (
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-400 bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/20 dark:text-emerald-300">
                <CheckCircle2 className="h-3 w-3" />
                Cached locally
              </span>
            ) : (
              <span className="inline-flex items-center rounded-full border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2 py-0.5 text-[10px] font-semibold text-slate-700 dark:text-slate-300">
                {tierStatus ? "Not downloaded" : "Status unknown"}
              </span>
            )}
          </div>
        </div>

        {isDownloading && active && (
          <div className="space-y-1">
            <div className="flex items-center justify-between text-[11px] tabular-nums text-sky-900 dark:text-sky-300">
              <span>
                {active.phase === "verifying"
                  ? "Verifying SHA-256…"
                  : `Downloading ${active.fileName}…`}
              </span>
              <span>
                {formatMegabytes(active.loadedBytes)} / {formatMegabytes(active.totalBytes)} (
                {active.percent}%)
              </span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-sky-200 dark:bg-sky-950/70">
              <div
                className="h-full rounded-full bg-blue-700 transition-all duration-150 dark:bg-sky-400"
                style={{ width: `${Math.max(0, Math.min(100, active.percent))}%` }}
              />
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2 pt-0.5">
          {tier && !isCached && (
            <button
              type="button"
              disabled={actionBusy || !tier}
              onClick={() => void handleDownloadTier(tierId)}
              className="inline-flex min-h-7 items-center gap-1.5 rounded-md bg-blue-700 px-2.5 py-1 text-[11px] font-semibold text-white transition hover:bg-blue-800 disabled:opacity-50 dark:bg-blue-600 dark:hover:bg-blue-500"
            >
              {isDownloading ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Download className="h-3 w-3" />
              )}
              Download Now
            </button>
          )}
          {isDownloading && (
            <button
              type="button"
              onClick={() => abortRef.current?.abort()}
              className="inline-flex min-h-7 items-center rounded-md border border-[var(--border-strong)] px-2.5 py-1 text-[11px] font-semibold text-slate-800 hover:bg-[var(--bg-hover)] dark:text-slate-200"
            >
              Cancel
            </button>
          )}
          {tier && isCached && (
            <button
              type="button"
              disabled={actionBusy}
              onClick={() => void handleEvictTier(tierId)}
              className="inline-flex min-h-7 items-center gap-1 rounded-md border border-[var(--border-subtle)] px-2.5 py-1 text-[11px] font-medium text-slate-700 transition hover:bg-[var(--bg-hover)] disabled:opacity-50 dark:text-slate-300"
            >
              <Trash2 className="h-3 w-3" />
              Remove
            </button>
          )}
        </div>
      </div>
    );
  };

  const stockfishChoices: Array<{ value: StockfishTierChoice; label: string; sub: string }> = [
    { value: "lite", label: "Lite ~1.7 MB", sub: "Fast default (single-thread)" },
    {
      value: "full",
      label: "Full ~94 MB",
      sub: isCrossOriginIsolated ? "Multi-threaded (COOP/COEP)" : "Single-threaded",
    },
  ];

  const maiaChoices: Array<{ value: Maia3TierChoice; label: string; sub: string }> = [
    { value: "5m", label: "5M Fast", sub: "Lightweight default" },
    { value: "23m", label: "23M Accurate", sub: "Heavy desktop tier" },
    ...(has79mInManifest || prefs.maiaTier === "79m"
      ? [{ value: "79m" as const, label: "79M Desktop", sub: "~316 MB raw fp32" }]
      : []),
  ];

  return (
    <section
      aria-labelledby="engine-cache-heading"
      className="mb-4 space-y-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <Cpu className="h-4 w-4 text-sky-800 dark:text-sky-400" />
          <h3
            id="engine-cache-heading"
            className="text-xs font-semibold text-slate-900 dark:text-slate-100"
          >
            Engine Quality &amp; Offline Cache
          </h3>
        </div>
        <button
          type="button"
          disabled={refreshing || actionBusy}
          onClick={() => void refreshCacheState(true)}
          className="inline-flex min-h-7 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-2 py-1 text-[11px] font-medium text-slate-700 transition hover:bg-[var(--bg-hover)] disabled:opacity-50 dark:text-slate-300"
          aria-label={manifest ? "Refresh engine catalog" : "Load engine catalog"}
        >
          <RefreshCw className={`h-3 w-3 ${refreshing ? "animate-spin" : ""}`} />
          {manifest ? "Refresh" : "Load catalog"}
        </button>
      </div>

      {!manifest && (
        <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
          Load the optional engine catalog to check downloads. The local server can analyze games without it.
        </p>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-2.5 py-2 text-[11px]">
        <div className="flex items-center gap-1.5 text-slate-700 dark:text-slate-300">
          <HardDrive className="h-3.5 w-3.5 shrink-0" />
          <span>
            Cached:{" "}
            <strong className="tabular-nums text-slate-900 dark:text-slate-100">
              {status ? formatMegabytes(status.totalCachedBytes) : "Unavailable"}
            </strong>
            {status?.manifestVersion ? ` (v${status.manifestVersion})` : ""}
          </span>
        </div>
        <div className="tabular-nums text-slate-600 dark:text-slate-400">
          {status?.quota.available && status.quota.freeBytes !== null
            ? `Available: ${formatMegabytes(status.quota.freeBytes)}`
            : "Quota estimate unavailable"}
        </div>
      </div>

      {/* Stockfish Tier Selector */}
      <div className="space-y-1.5">
        <span className="block text-[11px] font-semibold text-slate-700 dark:text-slate-300">
          Stockfish 19 Tier
        </span>
        <div className="grid grid-cols-2 gap-2">
          {stockfishChoices.map((opt) => {
            const active = prefs.stockfishTier === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                aria-pressed={active}
                onClick={() => updatePrefs({ stockfishTier: opt.value })}
                className={`min-h-10 rounded-lg border px-2.5 py-1.5 text-left transition focus-visible:ring-2 focus-visible:ring-sky-700 dark:focus-visible:ring-sky-400 ${
                  active
                    ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300"
                    : "border-[var(--border-subtle)] bg-[var(--bg-panel)] text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
                }`}
              >
                <div className="text-xs font-semibold">{opt.label}</div>
                <div className="text-[10px] opacity-85">{opt.sub}</div>
              </button>
            );
          })}
        </div>
      </div>

      {/* Maia-3 Tier Selector */}
      <div className="space-y-1.5">
        <span className="block text-[11px] font-semibold text-slate-700 dark:text-slate-300">
          Maia-3 Human-Like Tier (AGPL-3.0)
        </span>
        <div className={`grid gap-2 ${maiaChoices.length === 3 ? "grid-cols-3" : "grid-cols-2"}`}>
          {maiaChoices.map((opt) => {
            const active = prefs.maiaTier === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                aria-pressed={active}
                onClick={() => updatePrefs({ maiaTier: opt.value })}
                className={`min-h-10 rounded-lg border px-2.5 py-1.5 text-left transition focus-visible:ring-2 focus-visible:ring-sky-700 dark:focus-visible:ring-sky-400 ${
                  active
                    ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300"
                    : "border-[var(--border-subtle)] bg-[var(--bg-panel)] text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
                }`}
              >
                <div className="text-xs font-semibold">{opt.label}</div>
                <div className="text-[10px] opacity-85">{opt.sub}</div>
              </button>
            );
          })}
        </div>
      </div>

      {prefs.maiaTier === "79m" && (
        <div className="flex items-start gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-[11px] text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>
            Desktop-only warning: Maia-3 79M raw fp32 weights are ~316 MB and can crash mobile
            or low-RAM browser tabs. Prefer 5M Fast or 23M Accurate on laptops/phones.
          </span>
        </div>
      )}

      {/* Explicit >25 MB Opt-In */}
      <label className="flex cursor-pointer items-start gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-2.5 py-2 text-[11px] text-slate-700 dark:text-slate-300">
        <input
          type="checkbox"
          name="allowHeavyDownloads"
          checked={prefs.allowHeavyDownloads}
          onChange={(e) => updatePrefs({ allowHeavyDownloads: e.target.checked })}
          className="mt-0.5 h-4 w-4 accent-blue-700 dark:accent-sky-400"
        />
        <span>
          Allow large optional engine downloads (&gt;25 MB: Stockfish Full ~94 MB, Maia-3
          23M/79M) to be cached locally in this browser.
        </span>
      </label>

      {/* Selected Tier Download Status & Controls */}
      <div className="space-y-2">
        {renderTierRow(
          selectedStockfishTierId,
          prefs.stockfishTier === "full"
            ? isCrossOriginIsolated
              ? "Stockfish 19 Full (Multi-Threaded)"
              : "Stockfish 19 Full (Single-Threaded)"
            : "Stockfish 19 Lite (Fast)",
        )}
        {renderTierRow(
          selectedMaiaTierId,
          prefs.maiaTier === "79m"
            ? "Maia-3 79M (Desktop Only)"
            : prefs.maiaTier === "23m"
              ? "Maia-3 23M (Accurate)"
              : "Maia-3 5M (Fast)",
        )}
      </div>

      {manifestError && (
        <div className="rounded-md border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300">
          Could not load the engine catalog. {manifestError}
        </div>
      )}
      {actionError && (
        <div className="rounded-md border border-rose-400 bg-rose-100 px-2.5 py-2 text-[11px] text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
          {actionError}
        </div>
      )}
      {actionMessage && (
        <div className="rounded-md border border-emerald-400 bg-emerald-100 px-2.5 py-2 text-[11px] text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300">
          {actionMessage}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
        <p className="text-[10px] text-slate-600 dark:text-slate-400">
          No tracking IDs stored. Engine files stay local to your browser Cache API.
        </p>
        <button
          type="button"
          disabled={actionBusy}
          onClick={() => void handleClearAll()}
          className="inline-flex min-h-8 items-center gap-1.5 rounded-lg border border-rose-400 bg-rose-100 px-3 py-1.5 text-[11px] font-semibold text-rose-900 transition hover:bg-rose-200 disabled:opacity-50 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300 dark:hover:bg-rose-500/25"
        >
          <Trash2 className="h-3.5 w-3.5" />
          Clear Cache
        </button>
      </div>
    </section>
  );
}
