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
  /** Win, draw, loss per mille for the side to move, when the engine reports it. */
  wdl: [number, number, number] | null;
  pv: string[];
}

export interface StockfishAnalysisResult {
  tierId: StockfishTierId;
  bestMove: string | null;
  lines: StockfishAnalysisLine[];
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
  let wdl: [number, number, number] | null = null;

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
    } else if (tok === "wdl" && tokens[i + 3]) {
      wdl = [Number(tokens[i + 1]), Number(tokens[i + 2]), Number(tokens[i + 3])];
      i += 3;
    }
  }
  return { multipv, depth, cp, mate, wdl, pv };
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
    const workerBlobUrl = URL.createObjectURL(
      new Blob([`self.importScripts(${JSON.stringify(jsBlobUrl)});`], { type: "text/javascript" }),
    );
    // Stockfish.js 19 reads the WASM URL from the first field of its worker URL fragment.
    // A Blob worker has no sibling .wasm file for the loader to infer.
    const workerUrl = `${workerBlobUrl}#${encodeURIComponent(wasmBlobUrl)}`;
    this.blobUrls = [jsBlobUrl, wasmBlobUrl, workerBlobUrl];

    const onAbort = () => {
      this.terminate("Stockfish load canceled.");
    };
    options.signal?.addEventListener("abort", onAbort, { once: true });

    try {
      const worker = new Worker(workerUrl, { name: tierId });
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

    this.sendCommand("setoption name UCI_ShowWDL value true");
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

  /**
   * Pick a strength-limited reply move for Play AI, matching backend StockfishPool Elo mapping.
   * Always resets strength limits before returning so future analysis runs at full strength.
   */
  async playLimitedMove(
    fen: string,
    targetElo: number,
    options?: {
      movetimeMs?: number;
      depth?: number;
      signal?: AbortSignal;
    },
  ): Promise<string | null> {
    if (!this.worker || !this.activeTierId) {
      throw new Error("Stockfish worker must be loaded before selecting a move.");
    }
    if (options?.signal?.aborted) {
      throw makeAbortError("Stockfish move canceled.");
    }

    // Stockfish's documented UCI_Elo range is 1320-3190; below 1320 we
    // fall back to Skill Level 0-20.
    const clampedElo = Math.max(400, Math.min(3190, Math.round(targetElo)));
    const movetimeMs = Math.max(50, Math.round(options?.movetimeMs ?? 250));
    const depth = Math.max(1, Math.round(options?.depth ?? 10));

    try {
      this.sendCommand("setoption name MultiPV value 1");
      if (clampedElo >= 1320) {
        this.sendCommand("setoption name UCI_LimitStrength value true");
        this.sendCommand(`setoption name UCI_Elo value ${clampedElo}`);
      } else {
        const skill = Math.max(0, Math.min(20, Math.round((clampedElo - 400) / 100)));
        this.sendCommand("setoption name UCI_LimitStrength value false");
        this.sendCommand(`setoption name Skill Level value ${skill}`);
      }
      this.sendCommand(`position fen ${fen}`);

      return await new Promise<string | null>((resolve, reject) => {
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
          cancel(makeAbortError("Stockfish move canceled."));
        };
        const timer = setTimeout(() => {
          this.stop();
          cancel(new Error("Stockfish move timed out."));
        }, 15_000);
        const unsub = this.onLine((raw) => {
          const line = raw.trim();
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
        this.sendCommand(`go movetime ${movetimeMs} depth ${depth}`);
      });
    } finally {
      if (this.worker) {
        try {
          this.sendCommand("setoption name UCI_LimitStrength value false");
          this.sendCommand("setoption name Skill Level value 20");
        } catch {
          // Ignore reset errors if worker closed concurrently.
        }
      }
    }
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
