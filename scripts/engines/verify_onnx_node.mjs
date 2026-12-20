#!/usr/bin/env node
// Runs ONNX inference via onnxruntime-web (WASM) in Node for parity verification
// when Python onnxruntime wheels are unavailable (e.g., Python 3.15 on Windows).

import { readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(scriptDir, "..", "..");
const ortNodePath = path.join(
  repoRoot,
  "frontend",
  "node_modules",
  "onnxruntime-web",
  "dist",
  "ort.node.min.mjs",
);

const requestPath = process.argv[2];
if (!requestPath) {
  console.error("Usage: node verify_onnx_node.mjs <request.json>");
  process.exit(1);
}

const request = JSON.parse(await readFile(requestPath, "utf8"));
const ort = await import(pathToFileURL(ortNodePath).href);
ort.env.wasm.proxy = false;
ort.env.wasm.numThreads = 1;

const modelBuf = await readFile(request.modelPath);
const modelBytes = new Uint8Array(
  modelBuf.buffer.slice(modelBuf.byteOffset, modelBuf.byteOffset + modelBuf.byteLength),
);
const session = await ort.InferenceSession.create(modelBytes, {
  executionProviders: ["wasm"],
  graphOptimizationLevel: "all",
});

try {
  const inputNames = session.inputNames;
  const outputNames = session.outputNames;
  const channels = Number(request.channels);

  for (const item of request.cases) {
    const rawTokens = await readFile(item.tokensFile);
    const tokenBytes = rawTokens.buffer.slice(
      rawTokens.byteOffset,
      rawTokens.byteOffset + rawTokens.byteLength,
    );
    const tokens = new Float32Array(tokenBytes);
    const feeds = {
      [inputNames[0] ?? "tokens"]: new ort.Tensor("float32", tokens, [1, 64, channels]),
      [inputNames[1] ?? "self_elos"]: new ort.Tensor(
        "int64",
        BigInt64Array.from([BigInt(item.selfElo)]),
        [1],
      ),
      [inputNames[2] ?? "oppo_elos"]: new ort.Tensor(
        "int64",
        BigInt64Array.from([BigInt(item.oppoElo)]),
        [1],
      ),
    };
    const outputs = await session.run(feeds);
    const moveTensor = outputs[outputNames[0] ?? "logits_move"];
    const moveData = moveTensor.data;
    const f32 =
      moveData instanceof Float32Array ? moveData : Float32Array.from(moveData);
    await writeFile(
      item.outLogitsFile,
      Buffer.from(f32.buffer, f32.byteOffset, f32.byteLength),
    );
  }
} finally {
  if (typeof session.release === "function") {
    await session.release();
  }
}
