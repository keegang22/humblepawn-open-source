// Thin React hooks binding browserEngineController to Settings prefs, quota checks, and unmount cleanup.

import { useCallback, useEffect, useRef, useState } from "react";
import {
  loadEnginePreferences,
  saveEnginePreferences,
  subscribeEnginePreferences,
  type EnginePreferences,
} from "../config/engines.ts";
import {
  estimateStorageQuota,
  type StorageQuotaInfo,
} from "./engineCache.ts";
import {
  INITIAL_STOCKFISH_STATE,
  createStockfishSessionController,
  evaluateHeavyTierWarning,
  type HeavyTierWarning,
  type StockfishSessionState,
} from "./browserEngineController.ts";
import {
  resolveStockfishTierId,
  type StockfishTierId,
} from "./manifest.ts";

export function useEnginePreferences(): {
  prefs: EnginePreferences;
  quota: StorageQuotaInfo | null;
  crossOriginIsolated: boolean;
  resolvedStockfishTierId: StockfishTierId;
  updatePrefs: (patch: Partial<EnginePreferences>) => void;
} {
  const [prefs, setPrefs] = useState<EnginePreferences>(() => loadEnginePreferences());
  const currentPrefs = useRef(prefs);
  const [quota, setQuota] = useState<StorageQuotaInfo | null>(null);
  const crossOriginIsolated =
    typeof window !== "undefined" && window.crossOriginIsolated === true;

  useEffect(() => {
    const unsub = subscribeEnginePreferences((next) => {
      currentPrefs.current = next;
      setPrefs(next);
    });
    let cancelled = false;
    void estimateStorageQuota().then((info) => {
      if (!cancelled) setQuota(info);
    });
    return () => {
      cancelled = true;
      unsub();
    };
  }, []);

  const updatePrefs = useCallback((patch: Partial<EnginePreferences>) => {
    saveEnginePreferences({ ...currentPrefs.current, ...patch });
  }, []);

  return {
    prefs,
    quota,
    crossOriginIsolated,
    resolvedStockfishTierId: resolveStockfishTierId(prefs.stockfishTier, crossOriginIsolated),
    updatePrefs,
  };
}

export function useBrowserStockfish(options: {
  enabled: boolean;
  fen: string;
  prefs: EnginePreferences;
  quota: StorageQuotaInfo | null;
  crossOriginIsolated: boolean;
  depth?: number;
  multipv?: number;
}): {
  state: StockfishSessionState;
  tierId: StockfishTierId;
  warning: HeavyTierWarning | null;
} {
  const { enabled, fen, prefs, quota, crossOriginIsolated, depth = 12, multipv = 3 } = options;
  const [state, setState] = useState<StockfishSessionState>(INITIAL_STOCKFISH_STATE);
  const controllerRef = useRef<ReturnType<typeof createStockfishSessionController> | null>(null);
  const tierId = resolveStockfishTierId(prefs.stockfishTier, crossOriginIsolated);
  const warning = evaluateHeavyTierWarning(tierId, prefs.allowHeavyDownloads, quota);

  useEffect(() => {
    if (!enabled) {
      controllerRef.current?.dispose();
      controllerRef.current = null;
      setState(INITIAL_STOCKFISH_STATE);
      return;
    }
    if (warning?.requiresOptIn) {
      controllerRef.current?.dispose();
      controllerRef.current = null;
      setState({
        status: "idle",
        tierId,
        fen,
        lines: [],
        bestMove: null,
        whiteWinPct: null,
        error: null,
      });
      return;
    }
    if (!controllerRef.current) {
      controllerRef.current = createStockfishSessionController();
    }
    const timer = window.setTimeout(() => {
      void controllerRef.current?.analyzePosition({
        fen,
        tierChoice: prefs.stockfishTier,
        allowHeavyDownloads: prefs.allowHeavyDownloads,
        depth,
        multipv,
        onState: setState,
      });
    }, 120);
    return () => {
      window.clearTimeout(timer);
    };
  }, [
    depth,
    enabled,
    fen,
    multipv,
    prefs.allowHeavyDownloads,
    prefs.stockfishTier,
    tierId,
    warning?.requiresOptIn,
  ]);

  // Terminate worker and revoke Blob URLs on unmount.
  useEffect(() => {
    return () => {
      controllerRef.current?.dispose();
      controllerRef.current = null;
    };
  }, []);

  return { state, tierId, warning };
}
