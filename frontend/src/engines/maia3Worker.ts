/// <reference lib="webworker" />
// Lazy-loaded Web Worker running Maia-3 ONNX via onnxruntime-web (WebGPU -> WASM fallback).
// All ORT .wasm/.mjs binaries are fetched from R2 via ort.env.wasm.wasmPaths.

import {
  MAIA3_INPUT_CHANNELS,
  MAIA3_SQUARES,
  buildLegalMoveMask,
  buildMaia3InputTensor,
  sampleMoveFromLogits,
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

type OrtModule = typeof import("onnxruntime-web");
type OrtSession = import("onnxruntime-web").InferenceSession;

let ortModule: OrtModule | null = null;
let session: OrtSession | null = null;
let activeProvider: "webgpu" | "wasm" = "wasm";

async function loadOrt(ortWasmBaseUrl: string): Promise<OrtModule> {
  if (ortModule) return ortModule;
  const ort = await import("onnxruntime-web");
  const normalized = ortWasmBaseUrl.endsWith("/") ? ortWasmBaseUrl : `${ortWasmBaseUrl}/`;
  ort.env.wasm.wasmPaths = normalized;
  ort.env.wasm.proxy = false;
  ort.env.wasm.numThreads =
    self.crossOriginIsolated === true
      ? Math.max(1, Math.min(4, self.navigator?.hardwareConcurrency || 1))
      : 1;
  ortModule = ort;
  return ort;
}

async function createSessionWithFallback(
  ort: OrtModule,
  modelBytes: ArrayBuffer,
): Promise<{ session: OrtSession; provider: "webgpu" | "wasm" }> {
  const bytes = new Uint8Array(modelBytes);
  const canTryWebGpu =
    typeof navigator !== "undefined" &&
    "gpu" in navigator &&
    Boolean((navigator as Navigator & { gpu?: unknown }).gpu);

  if (canTryWebGpu) {
    try {
      const gpuSession = await ort.InferenceSession.create(bytes, {
        executionProviders: ["webgpu", "wasm"],
        graphOptimizationLevel: "all",
      });
      return { session: gpuSession, provider: "webgpu" };
    } catch {
      // Automatically fall back to WASM when WebGPU adapter/shader fails.
    }
  }

  const wasmSession = await ort.InferenceSession.create(bytes, {
    executionProviders: ["wasm"],
    graphOptimizationLevel: "all",
  });
  return { session: wasmSession, provider: "wasm" };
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
      const created = await createSessionWithFallback(ort, msg.modelBytes);
      session = created.session;
      activeProvider = created.provider;
      const reply: Maia3WorkerResponse = {
        type: "init_ok",
        requestId: msg.requestId,
        tierId: msg.tierId,
        provider: activeProvider,
      };
      self.postMessage(reply);
      return;
    }

    if (msg.type === "dispose") {
      if (session) {
        await session.release();
        session = null;
      }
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
      const history =
        msg.historyFens && msg.historyFens.length > 0 ? msg.historyFens : [msg.fen];
      const tokenArray = buildMaia3InputTensor(history);
      const clampedSelf = BigInt(Math.max(0, Math.min(5000, Math.round(msg.selfElo))));
      const clampedOppo = BigInt(Math.max(0, Math.min(5000, Math.round(msg.oppoElo))));

      const inputNames = session.inputNames;
      const feeds: Record<string, import("onnxruntime-web").Tensor> = {
        [inputNames[0] ?? "tokens"]: new ortModule.Tensor("float32", tokenArray, [
          1,
          MAIA3_SQUARES,
          MAIA3_INPUT_CHANNELS,
        ]),
        [inputNames[1] ?? "self_elos"]: new ortModule.Tensor(
          "int64",
          BigInt64Array.from([clampedSelf]),
          [1],
        ),
        [inputNames[2] ?? "oppo_elos"]: new ortModule.Tensor(
          "int64",
          BigInt64Array.from([clampedOppo]),
          [1],
        ),
      };

      const outputs = await session.run(feeds);
      const outputNames = session.outputNames;
      const moveTensor = outputs[outputNames[0] ?? "logits_move"];
      const valueTensor = outputs[outputNames[1] ?? "logits_value"];
      const moveLogits = moveTensor.data as Float32Array;
      const valueLogits = valueTensor.data as Float32Array;

      const { mask, turn } = buildLegalMoveMask(msg.fen);
      const topMoves = softmaxTopMoves(moveLogits, mask, turn, msg.multipv ?? 5);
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
          provider: activeProvider,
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
