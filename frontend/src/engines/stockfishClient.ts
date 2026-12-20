// Same-origin Blob Web Worker launcher for R2-cached Stockfish 19 JS + WASM binaries.

import {
  ensureEngineCached,
  getCachedAssetBuffer,
  type EngineDownloadProgress,
} from "./engineCache.ts";
import { resolveStockfishTierId, type StockfishTierChoice, type StockfishTierId } from "./manifest.ts";

export interface StockfishAnalysisLine {
  multipv: number;
  depth: number;
  cp: number | null;
  mate: number | null;
  pv: string[];
}

export interface StockfishAnalysisResult {
  tierId: StockfishTierId;
  bestMove: string | null;
  lines: StockfishAnalysisLine[];
}

function buildStockfishBootstrapScript(
  jsBlobUrl: string,
  wasmBlobUrl: string,
  wasmFileName: string,
): string {
  const safeJsUrl = JSON.stringify(jsBlobUrl);
  const safeWasmUrl = JSON.stringify(wasmBlobUrl);
  const safeWasmName = JSON.stringify(wasmFileName.toLowerCase());
  return `
const __SF_JS_URL = ${safeJsUrl};
const __SF_WASM_URL = ${safeWasmUrl};
const __SF_WASM_NAME = ${safeWasmName};
const __origFetch = self.fetch ? self.fetch.bind(self) : null;
if (__origFetch) {
  self.fetch = function(input, init) {
    const rawUrl = typeof input === "string" ? input : (input && input.url) || "";
    const lower = String(rawUrl).toLowerCase();
    if (lower.endsWith(".wasm") || lower.includes(__SF_WASM_NAME)) {
      return __origFetch(__SF_WASM_URL, init);
    }
    return __origFetch(input, init);
  };
}
const __prevLocateFile = typeof self.locateFile === "function" ? self.locateFile : null;
self.locateFile = function(path, prefix) {
  const lower = String(path || "").toLowerCase();
  if (lower.endsWith(".wasm") || lower.includes(__SF_WASM_NAME)) {
    return __SF_WASM_URL;
  }
  return __prevLocateFile ? __prevLocateFile(path, prefix) : (prefix || "") + path;
};
if (typeof self.Module === "undefined") {
  self.Module = {};
}
self.Module.locateFile = self.locateFile;
self.importScripts(__SF_JS_URL);
`;
}

function parseInfoLine(line: string): StockfishAnalysisLine | null {
  if (!line.startsWith("info ")) return null;
  const pvIdx = line.indexOf(" pv ");
  if (pvIdx === -1) return null;
  const tokens = line.slice(0, pvIdx).trim().split(/\s+/);
  const pv = line
    .slice(pvIdx + 4)
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (pv.length === 0) return null;

  let depth = 0;
  let multipv = 1;
  let cp: number | null = null;
  let mate: number | null = null;

  for (let i = 0; i < tokens.length; i += 1) {
    const tok = tokens[i];
    if (tok === "depth" && tokens[i + 1]) {
      depth = Number.parseInt(tokens[i + 1], 10);
      i += 1;
    } else if (tok === "multipv" && tokens[i + 1]) {
      multipv = Number.parseInt(tokens[i + 1], 10);
      i += 1;
    } else if (tok === "score" && tokens[i + 1] && tokens[i + 2]) {
      if (tokens[i + 1] === "cp") {
        cp = Number.parseInt(tokens[i + 2], 10);
      } else if (tokens[i + 1] === "mate") {
        mate = Number.parseInt(tokens[i + 2], 10);
      }
      i += 2;
    }
  }
  return { multipv, depth, cp, mate, pv };
}

function makeAbortError(message = "Stockfish operation aborted."): Error {
  if (typeof DOMException === "function") {
    return new DOMException(message, "AbortError");
  }
  const err = new Error(message);
  err.name = "AbortError";
  return err;
}

export class BrowserStockfishClient {
  private worker: Worker | null = null;
  private blobUrls: string[] = [];
  private activeTierId: StockfishTierId | null = null;
  private lineListeners = new Set<(line: string) => void>();
  private cancelPending = new Set<(err: Error) => void>();

  getTierId(): StockfishTierId | null {
    return this.activeTierId;
  }

  onLine(listener: (line: string) => void): () => void {
    this.lineListeners.add(listener);
    return () => {
      this.lineListeners.delete(listener);
    };
  }

  async load(options: {
    tierChoice: StockfishTierChoice;
    allowHeavyDownload: boolean;
    onProgress?: (progress: EngineDownloadProgress) => void;
    signal?: AbortSignal;
  }): Promise<StockfishTierId> {
    const isolated = typeof self !== "undefined" && self.crossOriginIsolated === true;
    const tierId = resolveStockfishTierId(options.tierChoice, isolated);

    if (this.worker && this.activeTierId === tierId) {
      return tierId;
    }

    this.terminate();

    if (options.signal?.aborted) {
      throw makeAbortError("Stockfish load canceled.");
    }

    const { manifest } = await ensureEngineCached(tierId, options.onProgress, {
      allowHeavyDownload: options.allowHeavyDownload,
      signal: options.signal,
    });

    if (options.signal?.aborted) {
      throw makeAbortError("Stockfish load canceled.");
    }

    const jsEntry = await getCachedAssetBuffer(tierId, "worker_js", { manifest });
    const wasmEntry = await getCachedAssetBuffer(tierId, "wasm", { manifest });
    if (options.signal?.aborted) {
      throw makeAbortError("Stockfish load canceled.");
    }
    if (!jsEntry || !wasmEntry) {
      throw new Error(
        `Cached files for ${tierId} are incomplete. Open Settings → Engine Quality & Offline Cache and re-download.`,
      );
    }

    const jsBlobUrl = URL.createObjectURL(
      new Blob([jsEntry.buffer], { type: "text/javascript" }),
    );
    const wasmBlobUrl = URL.createObjectURL(
      new Blob([wasmEntry.buffer], { type: "application/wasm" }),
    );
    const bootstrapCode = buildStockfishBootstrapScript(
      jsBlobUrl,
      wasmBlobUrl,
      wasmEntry.asset.fileName,
    );
    const workerBlobUrl = URL.createObjectURL(
      new Blob([bootstrapCode], { type: "text/javascript" }),
    );

    this.blobUrls = [jsBlobUrl, wasmBlobUrl, workerBlobUrl];

    const onAbort = () => {
      this.terminate("Stockfish load canceled.");
    };
    options.signal?.addEventListener("abort", onAbort, { once: true });

    try {
      const worker = new Worker(workerBlobUrl, { name: tierId });
      worker.onmessage = (event: MessageEvent<unknown>) => {
        const text = typeof event.data === "string" ? event.data : String(event.data ?? "");
        for (const listener of this.lineListeners) {
          listener(text);
        }
      };
      worker.onerror = () => {
        this.terminate("Stockfish Web Worker crashed unexpectedly.");
      };
      this.worker = worker;
      this.activeTierId = tierId;

      await this.waitForToken("uci", "uciok", 20_000, options.signal);
      await this.waitForToken("isready", "readyok", 20_000, options.signal);
      return tierId;
    } catch (err) {
      this.terminate();
      throw err;
    } finally {
      options.signal?.removeEventListener("abort", onAbort);
    }
  }

  sendCommand(command: string): void {
    if (!this.worker) {
      throw new Error("Stockfish worker is not loaded.");
    }
    this.worker.postMessage(command);
  }

  private waitForToken(
    command: string,
    token: string,
    timeoutMs: number,
    signal?: AbortSignal,
  ): Promise<void> {
    if (signal?.aborted) {
      return Promise.reject(makeAbortError("Stockfish load canceled."));
    }
    return new Promise((resolve, reject) => {
      let settled = false;
      const cleanup = () => {
        clearTimeout(timer);
        unsub();
        this.cancelPending.delete(cancel);
        signal?.removeEventListener("abort", handleAbort);
      };
      const cancel = (err: Error) => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(err);
      };
      const handleAbort = () => cancel(makeAbortError("Stockfish load canceled."));
      const timer = setTimeout(() => {
        cancel(new Error(`Stockfish timed out waiting for '${token}'.`));
      }, timeoutMs);
      const unsub = this.onLine((line) => {
        if (line.trim() === token || line.startsWith(`${token} `)) {
          if (settled) return;
          settled = true;
          cleanup();
          resolve();
        }
      });
      this.cancelPending.add(cancel);
      signal?.addEventListener("abort", handleAbort, { once: true });
      this.sendCommand(command);
    });
  }

  async analyzeFen(
    fen: string,
    options?: {
      depth?: number;
      multipv?: number;
      movetimeMs?: number;
      signal?: AbortSignal;
      onUpdate?: (lines: StockfishAnalysisLine[]) => void;
    },
  ): Promise<StockfishAnalysisResult> {
    if (!this.worker || !this.activeTierId) {
      throw new Error("Stockfish worker must be loaded before analysis.");
    }
    if (options?.signal?.aborted) {
      throw makeAbortError("Stockfish analysis canceled.");
    }
    const tierId = this.activeTierId;
    const multipv = Math.max(1, Math.min(5, options?.multipv ?? 1));
    const depth = options?.depth ?? 12;
    const byMultiPv = new Map<number, StockfishAnalysisLine>();

    this.sendCommand(`setoption name MultiPV value ${multipv}`);
    this.sendCommand(`position fen ${fen}`);

    const bestMove = await new Promise<string | null>((resolve, reject) => {
      let settled = false;
      const cleanup = () => {
        clearTimeout(timer);
        unsub();
        this.cancelPending.delete(cancel);
        options?.signal?.removeEventListener("abort", handleAbort);
      };
      const cancel = (err: Error) => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(err);
      };
      const handleAbort = () => {
        this.stop();
        cancel(makeAbortError("Stockfish analysis canceled."));
      };
      const timer = setTimeout(() => {
        this.stop();
        cancel(new Error("Stockfish analysis timed out."));
      }, 60_000);
      const unsub = this.onLine((raw) => {
        const line = raw.trim();
        const parsed = parseInfoLine(line);
        if (parsed) {
          byMultiPv.set(parsed.multipv, parsed);
          if (options?.onUpdate) {
            options.onUpdate(
              Array.from(byMultiPv.values()).sort((a, b) => a.multipv - b.multipv),
            );
          }
          return;
        }
        if (line.startsWith("bestmove ")) {
          if (settled) return;
          settled = true;
          cleanup();
          const mv = line.split(/\s+/)[1] ?? null;
          resolve(mv === "(none)" || mv === "0000" ? null : mv);
        }
      });
      this.cancelPending.add(cancel);
      options?.signal?.addEventListener("abort", handleAbort, { once: true });
      if (options?.movetimeMs) {
        this.sendCommand(`go movetime ${Math.max(50, Math.round(options.movetimeMs))}`);
      } else {
        this.sendCommand(`go depth ${Math.max(1, Math.round(depth))}`);
      }
    });

    return {
      tierId,
      bestMove,
      lines: Array.from(byMultiPv.values()).sort((a, b) => a.multipv - b.multipv),
    };
  }

  stop(): void {
    if (this.worker) {
      this.worker.postMessage("stop");
    }
  }

  terminate(reason = "Stockfish worker terminated."): void {
    const cancelers = Array.from(this.cancelPending);
    this.cancelPending.clear();
    for (const cancel of cancelers) {
      cancel(new Error(reason));
    }
    this.lineListeners.clear();
    if (this.worker) {
      try {
        this.worker.postMessage("quit");
      } catch {
        // Ignore send errors on closing worker.
      }
      this.worker.terminate();
      this.worker = null;
    }
    for (const url of this.blobUrls) {
      URL.revokeObjectURL(url);
    }
    this.blobUrls = [];
    this.activeTierId = null;
  }
}
