// Framework-agnostic lifecycle controllers and helpers for browser-cached Stockfish 19 and Maia-3.

import { Chess } from "chess.js";
import { HEAVY_TIER_THRESHOLD_BYTES } from "../config/engines.ts";
import {
  clearDownloadBanner,
  publishEngineDownloadError,
  type EngineDownloadProgress,
  type StorageQuotaInfo,
} from "./engineCache.ts";
import {
  formatMegabytes,
  resolveMaia3TierId,
  resolveStockfishTierId,
  type EngineTierId,
  type Maia3TierChoice,
  type Maia3TierId,
  type StockfishTierChoice,
  type StockfishTierId,
} from "./manifest.ts";
import { getLazyMaia3Client } from "./maia3Client.ts";
import type { Maia3PredictionResult } from "./maia3Worker.ts";
import {
  BrowserStockfishClient,
  type StockfishAnalysisLine,
  type StockfishAnalysisResult,
} from "./stockfishClient.ts";

const STORAGE_SAFETY_HEADROOM_BYTES = 16 * 1024 * 1024;

// Approximate fallback sizes used solely for pre-download quota/opt-in warnings before manifest.json loads.
export const APPROX_TIER_BYTES: Record<EngineTierId, number> = {
  "stockfish-19-lite-single": Math.round(1.7 * 1024 * 1024),
  "stockfish-19-single": 94 * 1024 * 1024,
  "stockfish-19": 94 * 1024 * 1024,
  "maia3-5m": 20 * 1024 * 1024,
  "maia3-23m": 92 * 1024 * 1024,
  "maia3-79m": 316 * 1024 * 1024,
};

export function getStockfishTierLabel(tierId: StockfishTierId): string {
  switch (tierId) {
    case "stockfish-19-lite-single":
      return "SF19 Lite";
    case "stockfish-19-single":
      return "SF19 Single";
    case "stockfish-19":
      return "SF19 Multi-Thread";
  }
}

export function getMaia3TierLabel(tierId: Maia3TierId): string {
  switch (tierId) {
    case "maia3-5m":
      return "Maia-3 5M";
    case "maia3-23m":
      return "Maia-3 23M";
    case "maia3-79m":
      return "Maia-3 79M";
  }
}

export function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  return (err as { name?: string }).name === "AbortError";
}

export function getSideToMoveFromFen(fen: string): "w" | "b" {
  const parts = fen.trim().split(/\s+/);
  return parts[1] === "b" ? "b" : "w";
}

/**
 * Convert Stockfish side-to-move centipawn or mate score into White Win% (0-100).
 * Uses the standard Lichess logistic scaling constant.
 */
export function cpOrMateToWhiteWinPct(
  cp: number | null,
  mate: number | null,
  sideToMove: "w" | "b",
): number | null {
  if (mate !== null && Number.isFinite(mate)) {
    if (mate === 0) return sideToMove === "w" ? 0 : 100;
    const whiteMate = sideToMove === "w" ? mate : -mate;
    return whiteMate > 0 ? 100 : 0;
  }
  if (cp !== null && Number.isFinite(cp)) {
    const cpWhite = sideToMove === "w" ? cp : -cp;
    const winPct = 50 + 50 * (2 / (1 + Math.exp(-0.00368208 * cpWhite)) - 1);
    return Math.max(0, Math.min(100, winPct));
  }
  return null;
}

export function formatEngineScore(
  cp: number | null,
  mate: number | null,
  sideToMove: "w" | "b",
): string {
  if (mate !== null && Number.isFinite(mate)) {
    const whiteMate = sideToMove === "w" ? mate : -mate;
    if (whiteMate === 0) return "#";
    return whiteMate > 0 ? `M${whiteMate}` : `-M${Math.abs(whiteMate)}`;
  }
  if (cp !== null && Number.isFinite(cp)) {
    const cpWhite = sideToMove === "w" ? cp : -cp;
    const pawns = cpWhite / 100;
    return `${pawns >= 0 ? "+" : ""}${pawns.toFixed(2)}`;
  }
  return "—";
}

export function formatPvToSan(fen: string, pvUci: string[], maxPlies = 6): string[] {
  const sanMoves: string[] = [];
  let board: Chess;
  try {
    board = new Chess(fen);
  } catch {
    return sanMoves;
  }
  const limit = Math.max(1, Math.min(maxPlies, pvUci.length));
  for (let i = 0; i < limit; i += 1) {
    const uci = pvUci[i];
    if (!uci || uci.length < 4) break;
    const from = uci.slice(0, 2);
    const to = uci.slice(2, 4);
    const promotion = uci.length >= 5 ? uci[4].toLowerCase() : undefined;
    try {
      const moved = board.move({ from, to, promotion });
      if (!moved) break;
      sanMoves.push(moved.san);
    } catch {
      break;
    }
  }
  return sanMoves;
}

export function buildHistoryFensFromMoves(
  movesUci: string[],
  fallbackFen: string,
  maxHistory = 8,
  startFen?: string,
): string[] {
  // Empty history signals failure to the worker without throwing during React rendering.
  if (!Number.isSafeInteger(maxHistory) || maxHistory < 1) return [];
  try {
    const board = new Chess(startFen ?? (movesUci.length ? undefined : fallbackFen));
    const fens = [board.fen()];
    for (const uci of movesUci) {
      if (!/^[a-h][1-8][a-h][1-8][qrbn]?$/.test(uci)) return [];
      const moved = board.move({ from: uci.slice(0, 2), to: uci.slice(2, 4), promotion: uci[4] });
      if (moved.lan !== uci) return [];
      fens.push(board.fen());
    }
    return fens.slice(-Math.min(maxHistory, 8));
  } catch {
    return [];
  }
}

export interface HeavyTierWarning {
  tierId: EngineTierId;
  approxBytes: number;
  requiresOptIn: boolean;
  lowQuota: boolean;
  desktopOnly: boolean;
  message: string;
}

export function evaluateHeavyTierWarning(
  tierId: EngineTierId,
  allowHeavyDownloads: boolean,
  quota: StorageQuotaInfo | null,
  knownBytes?: number,
): HeavyTierWarning | null {
  const approxBytes = knownBytes && knownBytes > 0 ? knownBytes : APPROX_TIER_BYTES[tierId];
  const isHeavy = approxBytes > HEAVY_TIER_THRESHOLD_BYTES;
  const desktopOnly = tierId === "maia3-79m";
  if (!isHeavy && !desktopOnly) return null;

  const requiresOptIn = isHeavy && !allowHeavyDownloads;
  const neededBytes = approxBytes + STORAGE_SAFETY_HEADROOM_BYTES;
  const lowQuota =
    Boolean(quota?.available && quota.freeBytes !== null && quota.freeBytes < neededBytes);

  const parts: string[] = [];
  const label =
    tierId.startsWith("stockfish")
      ? getStockfishTierLabel(tierId as StockfishTierId)
      : getMaia3TierLabel(tierId as Maia3TierId);

  if (desktopOnly) {
    parts.push(`${label} (~${formatMegabytes(approxBytes)} raw fp32) is desktop-only and may crash low-RAM tabs.`);
  } else {
    parts.push(`${label} is a large download (~${formatMegabytes(approxBytes)}).`);
  }
  if (lowQuota && quota?.freeBytes !== null && quota?.freeBytes !== undefined) {
    parts.push(
      `Low browser storage: ~${formatMegabytes(quota.freeBytes)} free, needs ~${formatMegabytes(neededBytes)} with headroom.`,
    );
  }
  if (requiresOptIn) {
    parts.push("Confirm >25 MB downloads before fetching from R2.");
  }

  return {
    tierId,
    approxBytes,
    requiresOptIn,
    lowQuota,
    desktopOnly,
    message: parts.join(" "),
  };
}

export interface StockfishClientLike {
  getTierId(): StockfishTierId | null;
  load(options: {
    tierChoice: StockfishTierChoice;
    allowHeavyDownload: boolean;
    onProgress?: (progress: EngineDownloadProgress) => void;
    signal?: AbortSignal;
  }): Promise<StockfishTierId>;
  analyzeFen(
    fen: string,
    options?: {
      depth?: number;
      multipv?: number;
      movetimeMs?: number;
      signal?: AbortSignal;
      onUpdate?: (lines: StockfishAnalysisLine[]) => void;
    },
  ): Promise<StockfishAnalysisResult>;
  stop(): void;
  terminate(): void;
}

export interface StockfishSessionState {
  status: "idle" | "loading" | "analyzing" | "ready" | "error";
  tierId: StockfishTierId | null;
  fen: string | null;
  lines: StockfishAnalysisLine[];
  bestMove: string | null;
  whiteWinPct: number | null;
  error: string | null;
}

export const INITIAL_STOCKFISH_STATE: StockfishSessionState = {
  status: "idle",
  tierId: null,
  fen: null,
  lines: [],
  bestMove: null,
  whiteWinPct: null,
  error: null,
};

export interface StockfishControllerDeps {
  createClient?: () => StockfishClientLike;
  isCrossOriginIsolated?: () => boolean;
  onErrorBanner?: (tierId: EngineTierId, label: string, message: string) => void;
  clearBanner?: (tierId?: EngineTierId) => void;
}

export function createStockfishSessionController(deps?: StockfishControllerDeps) {
  const createClient = deps?.createClient ?? (() => new BrowserStockfishClient());
  const isIsolated =
    deps?.isCrossOriginIsolated ??
    (() => typeof self !== "undefined" && self.crossOriginIsolated === true);
  const onErrorBanner = deps?.onErrorBanner ?? publishEngineDownloadError;
  const clearBanner = deps?.clearBanner ?? clearDownloadBanner;

  let client: StockfishClientLike | null = null;
  let loadedTierId: StockfishTierId | null = null;
  let generation = 0;
  let activeAbort: AbortController | null = null;

  const dispose = () => {
    generation += 1;
    activeAbort?.abort();
    activeAbort = null;
    if (client) {
      client.terminate();
      client = null;
    }
    loadedTierId = null;
  };

  const analyzePosition = async (input: {
    fen: string;
    tierChoice: StockfishTierChoice;
    allowHeavyDownloads: boolean;
    depth?: number;
    multipv?: number;
    onState: (state: StockfishSessionState) => void;
  }): Promise<void> => {
    const targetTier = resolveStockfishTierId(input.tierChoice, isIsolated());
    const myGen = ++generation;
    activeAbort?.abort();
    const controller = new AbortController();
    activeAbort = controller;

    if (client && loadedTierId && loadedTierId !== targetTier) {
      client.terminate();
      client = null;
      loadedTierId = null;
    }

    const activeClient = client ?? createClient();
    client = activeClient;

    try {
      if (loadedTierId !== targetTier) {
        input.onState({
          status: "loading",
          tierId: targetTier,
          fen: input.fen,
          lines: [],
          bestMove: null,
          whiteWinPct: null,
          error: null,
        });
        const resolved = await activeClient.load({
          tierChoice: input.tierChoice,
          allowHeavyDownload: input.allowHeavyDownloads,
          signal: controller.signal,
        });
        if (myGen !== generation || controller.signal.aborted) {
          return;
        }
        loadedTierId = resolved;
        clearBanner(resolved);
      }

      const sideToMove = getSideToMoveFromFen(input.fen);
      input.onState({
        status: "analyzing",
        tierId: loadedTierId,
        fen: input.fen,
        lines: [],
        bestMove: null,
        whiteWinPct: null,
        error: null,
      });

      const result = await activeClient.analyzeFen(input.fen, {
        depth: input.depth ?? 12,
        multipv: input.multipv ?? 3,
        signal: controller.signal,
        onUpdate: (liveLines) => {
          if (myGen !== generation || controller.signal.aborted) return;
          const primary = liveLines[0] ?? null;
          input.onState({
            status: "analyzing",
            tierId: loadedTierId,
            fen: input.fen,
            lines: liveLines,
            bestMove: primary?.pv[0] ?? null,
            whiteWinPct: primary
              ? cpOrMateToWhiteWinPct(primary.cp, primary.mate, sideToMove)
              : null,
            error: null,
          });
        },
      });

      if (myGen !== generation || controller.signal.aborted) return;
      const primary = result.lines[0] ?? null;
      input.onState({
        status: "ready",
        tierId: result.tierId,
        fen: input.fen,
        lines: result.lines,
        bestMove: result.bestMove ?? primary?.pv[0] ?? null,
        whiteWinPct: primary
          ? cpOrMateToWhiteWinPct(primary.cp, primary.mate, sideToMove)
          : null,
        error: null,
      });
    } catch (err) {
      if (myGen !== generation || controller.signal.aborted || isAbortError(err)) {
        return;
      }
      const message =
        err instanceof Error ? err.message : "Failed to run browser Stockfish analysis.";
      onErrorBanner(targetTier, getStockfishTierLabel(targetTier), message);
      input.onState({
        status: "error",
        tierId: targetTier,
        fen: input.fen,
        lines: [],
        bestMove: null,
        whiteWinPct: null,
        error: message,
      });
    }
  };

  return { analyzePosition, dispose };
}

export interface Maia3ClientLike {
  getLoadedTierId(): Maia3TierId | null;
  getExecutionProvider(): "webgpu" | "wasm" | null;
  load(options: {
    tierChoice: Maia3TierChoice;
    allowHeavyDownload: boolean;
    onProgress?: (progress: EngineDownloadProgress) => void;
    signal?: AbortSignal;
  }): Promise<{ tierId: Maia3TierId; provider: "webgpu" | "wasm" }>;
  predict(input: {
    fen: string;
    historyFens?: string[];
    selfElo: number;
    oppoElo: number;
    multipv?: number;
    temperature?: number;
    topP?: number;
    queryMoves?: string[];
  }): Promise<Maia3PredictionResult>;
  dispose(): void;
}

export interface Maia3SessionState {
  status: "idle" | "loading" | "predicting" | "ready" | "error";
  tierId: Maia3TierId | null;
  provider: "webgpu" | "wasm" | null;
  fen: string | null;
  result: Maia3PredictionResult | null;
  error: string | null;
}

export const INITIAL_MAIA3_STATE: Maia3SessionState = {
  status: "idle",
  tierId: null,
  provider: null,
  fen: null,
  result: null,
  error: null,
};

export interface Maia3ControllerDeps {
  getClient?: () => Maia3ClientLike;
  onErrorBanner?: (tierId: EngineTierId, label: string, message: string) => void;
  clearBanner?: (tierId?: EngineTierId) => void;
}

export function createMaia3SessionController(deps?: Maia3ControllerDeps) {
  const getClient = deps?.getClient ?? (() => getLazyMaia3Client());
  const onErrorBanner = deps?.onErrorBanner ?? publishEngineDownloadError;
  const clearBanner = deps?.clearBanner ?? clearDownloadBanner;

  let activeClient: Maia3ClientLike | null = null;
  let loadedTierId: Maia3TierId | null = null;
  let activeProvider: "webgpu" | "wasm" | null = null;
  let generation = 0;
  let activeAbort: AbortController | null = null;

  const dispose = () => {
    generation += 1;
    activeAbort?.abort();
    activeAbort = null;
    if (activeClient) {
      activeClient.dispose();
      activeClient = null;
    }
    loadedTierId = null;
    activeProvider = null;
  };

  const predictPosition = async (input: {
    fen: string;
    historyFens?: string[];
    selfElo: number;
    oppoElo: number;
    tierChoice: Maia3TierChoice;
    allowHeavyDownloads: boolean;
    multipv?: number;
    temperature?: number;
    topP?: number;
    onState: (state: Maia3SessionState) => void;
  }): Promise<void> => {
    const targetTier = resolveMaia3TierId(input.tierChoice);
    const myGen = ++generation;
    activeAbort?.abort();
    const controller = new AbortController();
    activeAbort = controller;

    if (activeClient && loadedTierId && loadedTierId !== targetTier) {
      activeClient.dispose();
      loadedTierId = null;
      activeProvider = null;
    }

    const client = activeClient ?? getClient();
    activeClient = client;

    try {
      if (loadedTierId !== targetTier || !activeProvider) {
        input.onState({
          status: "loading",
          tierId: targetTier,
          provider: null,
          fen: input.fen,
          result: null,
          error: null,
        });
        const loaded = await client.load({
          tierChoice: input.tierChoice,
          allowHeavyDownload: input.allowHeavyDownloads,
          signal: controller.signal,
        });
        if (myGen !== generation || controller.signal.aborted) {
          return;
        }
        loadedTierId = loaded.tierId;
        activeProvider = loaded.provider;
        clearBanner(loaded.tierId);
      }

      input.onState({
        status: "predicting",
        tierId: loadedTierId,
        provider: activeProvider,
        fen: input.fen,
        result: null,
        error: null,
      });

      const result = await client.predict({
        fen: input.fen,
        historyFens: input.historyFens,
        selfElo: input.selfElo,
        oppoElo: input.oppoElo,
        multipv: input.multipv ?? 5,
        temperature: input.temperature ?? 0.0,
        topP: input.topP ?? 1.0,
      });

      if (myGen !== generation || controller.signal.aborted) return;
      input.onState({
        status: "ready",
        tierId: loadedTierId,
        provider: result.provider,
        fen: input.fen,
        result,
        error: null,
      });
    } catch (err) {
      if (myGen !== generation || controller.signal.aborted || isAbortError(err)) {
        return;
      }
      const message =
        err instanceof Error ? err.message : "Failed to run browser Maia-3 prediction.";
      onErrorBanner(targetTier, getMaia3TierLabel(targetTier), message);
      input.onState({
        status: "error",
        tierId: targetTier,
        provider: activeProvider,
        fen: input.fen,
        result: null,
        error: message,
      });
    }
  };

  return { predictPosition, dispose };
}
