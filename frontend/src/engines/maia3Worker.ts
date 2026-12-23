/// <reference lib="webworker" />
// Lazy-loaded Web Worker running Maia-3 ONNX via onnxruntime-web WASM.
// All ORT .wasm/.mjs binaries are fetched from R2 with mode="cors" and credentials="omit".
// The .mjs loader is wrapped in a same-origin Blob URL so CSP script-src needs no remote origin.

import {
  MAIA3_INPUT_CHANNELS,
  MAIA3_SQUARES,
  buildLegalMoveMask,
  buildMaia3InputTensor,
  maiaRating,
  readMaiaOutputs,
  validateMaiaNames,
  sampleMoveFromLogits,
  softmaxMoveProbabilities,
  softmaxTopMoves,
  wdlFromValueLogits,
  type Maia3PredictedMove,
} from "./chessMoveCodec.ts";

export interface Maia3WorkerInitMessage {
  type: "init";
  requestId: number;
  modelBytes: ArrayBuffer;
  ortWasmBaseUrl: string;
  tierId: string;
}

export interface Maia3WorkerPredictMessage {
  type: "predict";
  requestId: number;
  fen: string;
  historyFens?: string[];
  selfElo: number;
  oppoElo: number;
  multipv?: number;
  temperature?: number;
  topP?: number;
  /** Optional UCI moves to return exact full-softmax probabilities for (untruncated). */
  queryMoves?: string[];
}

export interface Maia3WorkerDisposeMessage {
  type: "dispose";
  requestId: number;
}

export type Maia3WorkerRequest =
  | Maia3WorkerInitMessage
  | Maia3WorkerPredictMessage
  | Maia3WorkerDisposeMessage;

export interface Maia3PredictionResult {
  chosenMove: string | null;
  topMoves: Maia3PredictedMove[];
  wdlPermille: [number, number, number];
  provider: "webgpu" | "wasm";
  moveProbabilities?: Record<string, number>;
}

export type Maia3WorkerResponse =
  | {
      type: "init_ok";
      requestId: number;
      tierId: string;
      provider: "webgpu" | "wasm";
    }
  | {
      type: "predict_ok";
      requestId: number;
      result: Maia3PredictionResult;
    }
  | {
      type: "dispose_ok";
      requestId: number;
    }
  | {
      type: "error";
      requestId: number;
      message: string;
    };

type OrtModule = typeof import("onnxruntime-web/wasm");
type OrtSession = import("onnxruntime-web").InferenceSession;

const ORT_WASM_MODULE_FILE = "ort-wasm-simd-threaded.mjs";
const ORT_WASM_BINARY_FILE = "ort-wasm-simd-threaded.wasm";

let ortModule: OrtModule | null = null;
let ortMjsBlobUrl: string | null = null;
let session: OrtSession | null = null;

function revokeOrtBlobUrl(): void {
  if (ortMjsBlobUrl) {
    URL.revokeObjectURL(ortMjsBlobUrl);
    ortMjsBlobUrl = null;
  }
}

async function fetchOrtModuleBlobUrl(mjsUrl: string): Promise<string> {
  const response = await fetch(mjsUrl, { mode: "cors", credentials: "omit" });
  if (!response.ok) {
    throw new Error(
      `Failed to download ONNX Runtime module (${response.status} ${response.statusText}) from ${mjsUrl}.`,
    );
  }
  const source = await response.text();
  return URL.createObjectURL(new Blob([source], { type: "text/javascript" }));
}

async function loadOrt(ortWasmBaseUrl: string): Promise<OrtModule> {
  if (ortModule) return ortModule;
  // ORT 1.31.1 WebGPU divides the Maia-3 self-Elo by 5000 twice on the
  // published graph. Use the WASM provider, which matches the FP32 checkpoint.
  const ort = await import("onnxruntime-web/wasm");
  const normalized = ortWasmBaseUrl.endsWith("/") ? ortWasmBaseUrl : `${ortWasmBaseUrl}/`;
  const mjsUrl = `${normalized}${ORT_WASM_MODULE_FILE}`;
  const wasmUrl = `${normalized}${ORT_WASM_BINARY_FILE}`;
  // Preload the cross-origin ES module via CORS fetch into a same-origin Blob URL
  // because CSP script-src allows blob: but intentionally excludes remote CDN origins.
  revokeOrtBlobUrl();
  const blobUrl = await fetchOrtModuleBlobUrl(mjsUrl);
  ortMjsBlobUrl = blobUrl;
  ort.env.wasm.wasmPaths = {
    mjs: blobUrl,
    wasm: wasmUrl,
  };
  ort.env.wasm.proxy = false;
  ort.env.wasm.numThreads =
    self.crossOriginIsolated === true
      ? Math.max(1, Math.min(4, self.navigator?.hardwareConcurrency || 1))
      : 1;
  ortModule = ort;
  return ort;
}

self.onmessage = async (event: MessageEvent<Maia3WorkerRequest>) => {
  const msg = event.data;
  try {
    if (msg.type === "init") {
      if (session) {
        await session.release();
        session = null;
      }
      const ort = await loadOrt(msg.ortWasmBaseUrl);
      const created = await ort.InferenceSession.create(new Uint8Array(msg.modelBytes), {
        executionProviders: ["wasm"],
        graphOptimizationLevel: "all",
      });
      try {
        validateMaiaNames(created.inputNames, created.outputNames);
      } catch (error) {
        await created.release();
        throw error;
      }
      session = created;
      const reply: Maia3WorkerResponse = {
        type: "init_ok",
        requestId: msg.requestId,
        tierId: msg.tierId,
        provider: "wasm",
      };
      self.postMessage(reply);
      return;
    }

    if (msg.type === "dispose") {
      if (session) {
        await session.release();
        session = null;
      }
      revokeOrtBlobUrl();
      const reply: Maia3WorkerResponse = {
        type: "dispose_ok",
        requestId: msg.requestId,
      };
      self.postMessage(reply);
      return;
    }

    if (msg.type === "predict") {
      if (!ortModule || !session) {
        throw new Error("Maia-3 model session is not initialized.");
      }
      if (!msg.historyFens || !msg.fen) throw new Error("Missing Maia-3 position history.");
      const tokenArray = buildMaia3InputTensor(msg.historyFens, msg.fen);
      const { mask, turn, legalCount } = buildLegalMoveMask(msg.fen);
      if (!legalCount) throw new Error("No legal Maia-3 move.");
      const feeds = {
        tokens: new ortModule.Tensor("float32", tokenArray, [1, MAIA3_SQUARES, MAIA3_INPUT_CHANNELS]),
        self_elos: new ortModule.Tensor("int64", BigInt64Array.of(maiaRating(msg.selfElo)), [1]),
        oppo_elos: new ortModule.Tensor("int64", BigInt64Array.of(maiaRating(msg.oppoElo)), [1]),
      };
      const { moveLogits, valueLogits } = readMaiaOutputs(await session.run(feeds));
      const topMoves = softmaxTopMoves(moveLogits, mask, turn, msg.multipv ?? 5);
      const moveProbabilities =
        msg.queryMoves && msg.queryMoves.length > 0
          ? softmaxMoveProbabilities(moveLogits, mask, turn, msg.queryMoves)
          : undefined;
      const chosenMove = sampleMoveFromLogits(
        moveLogits,
        mask,
        turn,
        msg.temperature ?? 0.0,
        msg.topP ?? 1.0,
      );
      const wdlPermille = wdlFromValueLogits(valueLogits);

      const reply: Maia3WorkerResponse = {
        type: "predict_ok",
        requestId: msg.requestId,
        result: {
          chosenMove,
          topMoves,
          wdlPermille,
          provider: "wasm",
          ...(moveProbabilities ? { moveProbabilities } : {}),
        },
      };
      self.postMessage(reply);
    }
  } catch (err) {
    const reply: Maia3WorkerResponse = {
      type: "error",
      requestId: msg.requestId,
      message: err instanceof Error ? err.message : "Maia-3 worker error.",
    };
    self.postMessage(reply);
  }
};
