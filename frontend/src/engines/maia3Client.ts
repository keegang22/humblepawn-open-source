// Lazy main-thread controller for the Maia-3 ONNX Web Worker.
// Only instantiated when the user opens Play AI or explicitly enables Maia evaluation.

import { ORT_WASM_BASE_URL } from "../config/engines.ts";
import {
  ensureEngineCached,
  getCachedAssetBuffer,
  type EngineDownloadProgress,
} from "./engineCache.ts";
import {
  resolveMaia3TierId,
  type Maia3TierChoice,
  type Maia3TierId,
} from "./manifest.ts";
import type {
  Maia3PredictionResult,
  Maia3WorkerRequest,
  Maia3WorkerResponse,
} from "./maia3Worker.ts";

type DistributiveOmit<T, K extends PropertyKey> = T extends unknown
  ? Omit<T, K>
  : never;

interface PendingRequest {
  resolve: (value: Maia3WorkerResponse) => void;
  reject: (reason: Error) => void;
}

export class LazyMaia3Client {
  private worker: Worker | null = null;
  private loadedTierId: Maia3TierId | null = null;
  private executionProvider: "webgpu" | "wasm" | null = null;
  private loadingTierId: Maia3TierId | null = null;
  private loadingPromise: Promise<{ tierId: Maia3TierId; provider: "webgpu" | "wasm" }> | null = null;
  private nextRequestId = 1;
  private pending = new Map<number, PendingRequest>();

  getLoadedTierId(): Maia3TierId | null {
    return this.loadedTierId;
  }

  getExecutionProvider(): "webgpu" | "wasm" | null {
    return this.executionProvider;
  }

  private ensureWorker(): Worker {
    if (this.worker) return this.worker;
    const worker = new Worker(new URL("./maia3Worker.ts", import.meta.url), {
      type: "module",
      name: "maia3-onnx-worker",
    });
    worker.onmessage = (event: MessageEvent<Maia3WorkerResponse>) => {
      const msg = event.data;
      const waiter = this.pending.get(msg.requestId);
      if (!waiter) return;
      this.pending.delete(msg.requestId);
      if (msg.type === "error") {
        waiter.reject(new Error(msg.message));
      } else {
        waiter.resolve(msg);
      }
    };
    worker.onerror = () => {
      const err = new Error("Maia-3 Web Worker crashed unexpectedly.");
      for (const waiter of this.pending.values()) {
        waiter.reject(err);
      }
      this.pending.clear();
      this.dispose();
    };
    this.worker = worker;
    return worker;
  }

  private callWorker(
    message: DistributiveOmit<Maia3WorkerRequest, "requestId">,
    transfer?: Transferable[],
  ): Promise<Maia3WorkerResponse> {
    const worker = this.ensureWorker();
    const requestId = this.nextRequestId;
    this.nextRequestId += 1;
    const payload = { ...message, requestId } as Maia3WorkerRequest;
    return new Promise((resolve, reject) => {
      this.pending.set(requestId, { resolve, reject });
      if (transfer && transfer.length > 0) {
        worker.postMessage(payload, transfer);
      } else {
        worker.postMessage(payload);
      }
    });
  }

  private raceWithAbort<T>(promise: Promise<T>, signal?: AbortSignal): Promise<T> {
    if (!signal) return promise;
    if (signal.aborted) {
      return Promise.reject(new DOMException("Maia-3 load canceled.", "AbortError"));
    }
    return new Promise<T>((resolve, reject) => {
      const onAbort = () => reject(new DOMException("Maia-3 load canceled.", "AbortError"));
      signal.addEventListener("abort", onAbort, { once: true });
      promise.then(
        (value) => {
          signal.removeEventListener("abort", onAbort);
          resolve(value);
        },
        (err) => {
          signal.removeEventListener("abort", onAbort);
          reject(err);
        },
      );
    });
  }

  async load(options: {
    tierChoice: Maia3TierChoice;
    allowHeavyDownload: boolean;
    onProgress?: (progress: EngineDownloadProgress) => void;
    signal?: AbortSignal;
  }): Promise<{ tierId: Maia3TierId; provider: "webgpu" | "wasm" }> {
    const requestedTier = resolveMaia3TierId(options.tierChoice);
    if (this.worker && this.loadedTierId === requestedTier && this.executionProvider) {
      return { tierId: requestedTier, provider: this.executionProvider };
    }
    if (options.signal?.aborted) {
      throw new DOMException("Maia-3 load canceled.", "AbortError");
    }
    if (this.loadingPromise && this.loadingTierId === requestedTier) {
      return this.raceWithAbort(this.loadingPromise, options.signal);
    }
    if (
      (this.loadedTierId && this.loadedTierId !== requestedTier) ||
      (this.loadingTierId && this.loadingTierId !== requestedTier)
    ) {
      this.dispose();
    }

    const loadTask = (async (): Promise<{ tierId: Maia3TierId; provider: "webgpu" | "wasm" }> => {
      const { manifest, tier } = await ensureEngineCached(requestedTier, options.onProgress, {
        allowHeavyDownload: options.allowHeavyDownload,
      });
      const modelEntry = await getCachedAssetBuffer(tier.id, "model_onnx", { manifest });
      if (!modelEntry) {
        throw new Error(
          `Cached ONNX file for ${tier.label} is missing. Open Settings → Engine Quality & Offline Cache and re-download.`,
        );
      }

      const ortBaseUrl = manifest.ort.baseUrl || ORT_WASM_BASE_URL;
      const modelBuffer = modelEntry.buffer.slice(0);
      let reply: Maia3WorkerResponse;
      try {
        reply = await this.callWorker(
          {
            type: "init",
            tierId: requestedTier,
            ortWasmBaseUrl: ortBaseUrl,
            modelBytes: modelBuffer,
          },
          [modelBuffer],
        );
      } catch (err) {
        // Terminate worker so a failed ORT initWasm() cannot poison subsequent retries.
        this.dispose();
        throw err;
      }
      if (reply.type !== "init_ok") {
        this.dispose();
        throw new Error("Unexpected response while initializing Maia-3 worker.");
      }
      this.loadedTierId = requestedTier;
      this.executionProvider = reply.provider;
      return { tierId: requestedTier, provider: reply.provider };
    })();

    this.loadingTierId = requestedTier;
    this.loadingPromise = loadTask;
    loadTask.finally(() => {
      if (this.loadingPromise === loadTask) {
        this.loadingPromise = null;
        this.loadingTierId = null;
      }
    }).catch(() => undefined);

    return this.raceWithAbort(loadTask, options.signal);
  }

  async predict(input: {
    fen: string;
    historyFens?: string[];
    selfElo: number;
    oppoElo: number;
    multipv?: number;
    temperature?: number;
    topP?: number;
    queryMoves?: string[];
  }): Promise<Maia3PredictionResult> {
    if (!this.worker || !this.loadedTierId) {
      throw new Error("Maia-3 model must be loaded before calling predict().");
    }
    const reply = await this.callWorker({
      type: "predict",
      fen: input.fen,
      historyFens: input.historyFens,
      selfElo: input.selfElo,
      oppoElo: input.oppoElo,
      multipv: input.multipv,
      temperature: input.temperature,
      topP: input.topP,
      queryMoves: input.queryMoves,
    });
    if (reply.type !== "predict_ok") {
      throw new Error("Unexpected response from Maia-3 prediction worker.");
    }
    return reply.result;
  }

  dispose(): void {
    this.loadingPromise = null;
    this.loadingTierId = null;
    if (this.worker) {
      this.worker.terminate();
      this.worker = null;
    }
    this.loadedTierId = null;
    this.executionProvider = null;
    for (const waiter of this.pending.values()) {
      waiter.reject(new Error("Maia-3 client disposed."));
    }
    this.pending.clear();
  }
}

let sharedClient: LazyMaia3Client | null = null;

export function getLazyMaia3Client(): LazyMaia3Client {
  if (!sharedClient) {
    sharedClient = new LazyMaia3Client();
  }
  return sharedClient;
}
