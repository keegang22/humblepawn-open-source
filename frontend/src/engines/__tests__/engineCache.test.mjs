import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test, { before } from "node:test";
import { verifyNoHeavyAssets } from "../../../scripts/verify-no-heavy-assets.mjs";
import {
  ChecksumMismatchError,
  HeavyDownloadOptInRequiredError,
  InsufficientStorageError,
  cleanupOldEngineCaches,
  clearAllCachedEngines,
  computeSha256Hex,
  ensureEngineCached,
  evictEngineTier,
  getCachedAssetBuffer,
  getCachedEngineStatus,
  loadActiveEngineManifest,
  resetCachedManifestForTests,
} from "../engineCache.ts";
import {
  ManifestValidationError,
  fetchEngineManifest,
  parseEngineManifest,
  resolveStockfishTierId,
} from "../manifest.ts";
import {
  saveEnginePreferences,
  subscribeEnginePreferences,
} from "../../config/engines.ts";
import { BrowserStockfishClient } from "../stockfishClient.ts";
import {
  cpOrMateToWhiteWinPct,
  createStockfishSessionController,
  evaluateHeavyTierWarning,
  formatEngineScore,
  formatPvToSan,
} from "../browserEngineController.ts";

before((context) => {
  context.diagnostic(
    "Evidence: Node unit tests with in-memory browser APIs, synthetic asset streams and worker wire simulations",
  );
});

class InMemoryCache {
  constructor() {
    this.entries = new Map();
  }
  async match(request) {
    const key = typeof request === "string" ? request : request.url;
    const stored = this.entries.get(key);
    return stored ? stored.clone() : undefined;
  }
  async put(request, response) {
    const key = typeof request === "string" ? request : request.url;
    this.entries.set(key, response.clone());
  }
  async delete(request) {
    const key = typeof request === "string" ? request : request.url;
    return this.entries.delete(key);
  }
  async keys() {
    return Array.from(this.entries.keys()).map((url) => new Request(url));
  }
}

class InMemoryCacheStorage {
  constructor() {
    this.caches = new Map();
  }
  async open(name) {
    if (!this.caches.has(name)) {
      this.caches.set(name, new InMemoryCache());
    }
    return this.caches.get(name);
  }
  async has(name) {
    return this.caches.has(name);
  }
  async delete(name) {
    return this.caches.delete(name);
  }
  async keys() {
    return Array.from(this.caches.keys());
  }
  async match(request) {
    for (const cache of this.caches.values()) {
      const hit = await cache.match(request);
      if (hit) return hit;
    }
    return undefined;
  }
}

async function sha256OfBytes(bytes) {
  return computeSha256Hex(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength));
}

function makeStreamingResponse(chunks, { contentType = "application/octet-stream", totalLength } = {}) {
  const stream = new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk);
      }
      controller.close();
    },
  });
  const headers = new Headers({ "Content-Type": contentType });
  if (totalLength !== undefined) {
    headers.set("Content-Length", String(totalLength));
  }
  return new Response(stream, { status: 200, headers });
}

function buildValidRawManifest({
  version = "2026.12.18.1",
  baseUrl = "https://assets.humblepawn.org",
  liteJsBytes,
  liteJsHash,
  liteWasmBytes,
  liteWasmHash,
  singleTotalBytes = 94 * 1024 * 1024,
} = {}) {
  const dummyHash = "a".repeat(64);
  const sfJsLen = liteJsBytes ?? 16;
  const sfWasmLen = liteWasmBytes ?? 24;
  const halfSingle = Math.floor(singleTotalBytes / 2);
  const otherHalfSingle = singleTotalBytes - halfSingle;

  return {
    schemaVersion: 1,
    manifestVersion: version,
    generatedAt: "2026-12-18T12:00:00Z",
    baseUrl,
    licensesUrl: `${baseUrl}/engines/THIRD_PARTY_LICENSES.md`,
    stockfish: {
      "stockfish-19-lite-single": {
        id: "stockfish-19-lite-single",
        family: "stockfish",
        label: "Stockfish 19 Lite (Fast)",
        version: "19.0.2",
        license: "GPL-3.0",
        licenseUrl: "https://www.gnu.org/licenses/gpl-3.0.html",
        sourceUrl: "https://github.com/nmrugg/stockfish.js",
        requiresCrossOriginIsolation: false,
        desktopOnlyWarning: false,
        totalBytes: sfJsLen + sfWasmLen,
        assets: [
          {
            role: "worker_js",
            fileName: "stockfish-19-lite-single.js",
            url: `${baseUrl}/engines/v${version}/stockfish/stockfish-19-lite-single.js`,
            bytes: sfJsLen,
            sha256: liteJsHash ?? dummyHash,
            contentType: "text/javascript",
          },
          {
            role: "wasm",
            fileName: "stockfish-19-lite-single.wasm",
            url: `${baseUrl}/engines/v${version}/stockfish/stockfish-19-lite-single.wasm`,
            bytes: sfWasmLen,
            sha256: liteWasmHash ?? dummyHash,
            contentType: "application/wasm",
          },
        ],
      },
      "stockfish-19-single": {
        id: "stockfish-19-single",
        family: "stockfish",
        label: "Stockfish 19 Full (Single-Threaded)",
        version: "19.0.2",
        license: "GPL-3.0",
        licenseUrl: "https://www.gnu.org/licenses/gpl-3.0.html",
        sourceUrl: "https://github.com/nmrugg/stockfish.js",
        requiresCrossOriginIsolation: false,
        desktopOnlyWarning: false,
        totalBytes: singleTotalBytes,
        assets: [
          {
            role: "worker_js",
            fileName: "stockfish-19-single.js",
            url: `${baseUrl}/engines/v${version}/stockfish/stockfish-19-single.js`,
            bytes: halfSingle,
            sha256: dummyHash,
            contentType: "text/javascript",
          },
          {
            role: "wasm",
            fileName: "stockfish-19-single.wasm",
            url: `${baseUrl}/engines/v${version}/stockfish/stockfish-19-single.wasm`,
            bytes: otherHalfSingle,
            sha256: dummyHash,
            contentType: "application/wasm",
          },
        ],
      },
      "stockfish-19": {
        id: "stockfish-19",
        family: "stockfish",
        label: "Stockfish 19 Full (Multi-Threaded)",
        version: "19.0.2",
        license: "GPL-3.0",
        licenseUrl: "https://www.gnu.org/licenses/gpl-3.0.html",
        sourceUrl: "https://github.com/nmrugg/stockfish.js",
        requiresCrossOriginIsolation: true,
        desktopOnlyWarning: false,
        totalBytes: singleTotalBytes,
        assets: [
          {
            role: "worker_js",
            fileName: "stockfish-19.js",
            url: `${baseUrl}/engines/v${version}/stockfish/stockfish-19.js`,
            bytes: halfSingle,
            sha256: dummyHash,
            contentType: "text/javascript",
          },
          {
            role: "wasm",
            fileName: "stockfish-19.wasm",
            url: `${baseUrl}/engines/v${version}/stockfish/stockfish-19.wasm`,
            bytes: otherHalfSingle,
            sha256: dummyHash,
            contentType: "application/wasm",
          },
        ],
      },
    },
  };
}

test("parseEngineManifest validates valid schema and rejects invalid manifests", () => {
  const valid = parseEngineManifest(buildValidRawManifest());
  assert.equal(valid.schemaVersion, 1);
  assert.equal(valid.manifestVersion, "2026.12.18.1");
  assert.equal(resolveStockfishTierId("lite", true), "stockfish-19-lite-single");
  assert.equal(resolveStockfishTierId("full", false), "stockfish-19-single");
  assert.equal(resolveStockfishTierId("full", true), "stockfish-19");

  const badSchema = buildValidRawManifest();
  badSchema.schemaVersion = 2;
  assert.throws(() => parseEngineManifest(badSchema), ManifestValidationError);

  const badHash = buildValidRawManifest();
  badHash.stockfish["stockfish-19-lite-single"].assets[0].sha256 = "not-a-hash";
  assert.throws(() => parseEngineManifest(badHash), ManifestValidationError);

  const badTotal = buildValidRawManifest();
  badTotal.stockfish["stockfish-19-lite-single"].totalBytes += 1;
  assert.throws(() => parseEngineManifest(badTotal), ManifestValidationError);

  const badHttpUrl = buildValidRawManifest();
  badHttpUrl.stockfish["stockfish-19-lite-single"].assets[0].url =
    "http://evil.example.com/stockfish.js";
  assert.throws(() => parseEngineManifest(badHttpUrl), ManifestValidationError);

  const badFileName = buildValidRawManifest();
  badFileName.stockfish["stockfish-19-lite-single"].assets[0].fileName = "../escape.js";
  assert.throws(() => parseEngineManifest(badFileName), ManifestValidationError);
});

test("cleanupOldEngineCaches deletes stale engine caches and preserves active and unrelated caches", async () => {
  const storage = new InMemoryCacheStorage();
  await storage.open("humblepawn-engines-v1.0.0");
  await storage.open("humblepawn-engines-v1.1.0");
  await storage.open("humblepawn-engines-v2.0.0");
  await storage.open("unrelated-app-cache-v1");

  const deleted = await cleanupOldEngineCaches("2.0.0", storage);
  assert.deepEqual(deleted.sort(), [
    "humblepawn-engines-v1.0.0",
    "humblepawn-engines-v1.1.0",
  ]);
  const remaining = (await storage.keys()).sort();
  assert.deepEqual(remaining, [
    "humblepawn-engines-v2.0.0",
    "unrelated-app-cache-v1",
  ]);
});

test("loading the manifest frees storage held by engine files it no longer lists", async () => {
  resetCachedManifestForTests();
  const raw = buildValidRawManifest({ version: "2.3.0" });
  // Older published manifests can still describe engine families this build does not know.
  raw.retired = { "retired-model": { id: "retired-model" } };
  const storage = new InMemoryCacheStorage();
  const cache = await storage.open("humblepawn-engines-v2.3.0");
  const [kept] = raw.stockfish["stockfish-19-lite-single"].assets;
  const retired = "https://assets.humblepawn.org/engines/v2.3.0/retired/model.bin";
  await cache.put(kept.url, new Response("kept"));
  await cache.put(retired, new Response("retired"));

  const manifest = await loadActiveEngineManifest({
    deps: {
      cacheStorage: storage,
      fetchImpl: async () => new Response(JSON.stringify(raw), { status: 200 }),
    },
  });
  assert.equal("retired" in manifest, false);
  assert.equal(await cache.match(retired), undefined);
  assert.ok(await cache.match(kept.url));
  resetCachedManifestForTests();
});

test("ensureEngineCached streams progress, verifies SHA-256, hits cache on reload, and supports evict/clear", async () => {
  resetCachedManifestForTests();
  const encoder = new TextEncoder();
  const jsBytes = encoder.encode("self.postMessage('uciok');");
  const wasmBytes = new Uint8Array([0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00, 1, 2, 3, 4]);
  const jsHash = await sha256OfBytes(jsBytes);
  const wasmHash = await sha256OfBytes(wasmBytes);

  const manifest = parseEngineManifest(
    buildValidRawManifest({
      version: "2.0.0",
      liteJsBytes: jsBytes.byteLength,
      liteJsHash: jsHash,
      liteWasmBytes: wasmBytes.byteLength,
      liteWasmHash: wasmHash,
    }),
  );

  const storage = new InMemoryCacheStorage();
  await storage.open("humblepawn-engines-v1.0.0");
  let fetchCalls = 0;

  const fetchImpl = async (url) => {
    fetchCalls += 1;
    if (String(url).endsWith(".js")) {
      return makeStreamingResponse([jsBytes.slice(0, 10), jsBytes.slice(10)], {
        contentType: "text/javascript",
        totalLength: jsBytes.byteLength,
      });
    }
    if (String(url).endsWith(".wasm")) {
      return makeStreamingResponse([wasmBytes.slice(0, 5), wasmBytes.slice(5)], {
        contentType: "application/wasm",
        totalLength: wasmBytes.byteLength,
      });
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const progressEvents = [];
  const first = await ensureEngineCached(
    "stockfish-19-lite-single",
    (evt) => progressEvents.push(evt),
    {
      manifest,
      deps: { cacheStorage: storage, fetchImpl },
    },
  );
  assert.equal(first.fromCache, false);
  assert.equal(fetchCalls, 2);
  assert.equal(await storage.has("humblepawn-engines-v1.0.0"), false);
  assert.ok(progressEvents.some((e) => e.phase === "downloading" && e.loadedBytes > 0));
  assert.ok(progressEvents.some((e) => e.phase === "verifying"));
  assert.equal(progressEvents[progressEvents.length - 1].phase, "cached");
  assert.equal(progressEvents[progressEvents.length - 1].percent, 100);

  const second = await ensureEngineCached("stockfish-19-lite-single", undefined, {
    manifest,
    deps: { cacheStorage: storage, fetchImpl },
  });
  assert.equal(second.fromCache, true);
  assert.equal(fetchCalls, 2);

  const statusBefore = await getCachedEngineStatus(manifest, { cacheStorage: storage });
  assert.equal(statusBefore.totalCachedBytes, jsBytes.byteLength + wasmBytes.byteLength);
  assert.equal(statusBefore.tiers["stockfish-19-lite-single"].cached, true);

  const evicted = await evictEngineTier("stockfish-19-lite-single", manifest, {
    cacheStorage: storage,
  });
  assert.equal(evicted, jsBytes.byteLength + wasmBytes.byteLength);

  const cleared = await clearAllCachedEngines({ cacheStorage: storage });
  assert.deepEqual(cleared, ["humblepawn-engines-v2.0.0"]);
});

test("cached engine bytes are verified on every read against the selected manifest", async () => {
  const tierId = "stockfish-19-lite-single";
  const bytes = new TextEncoder().encode("verified worker");
  const hash = await sha256OfBytes(bytes);
  const manifest = parseEngineManifest(buildValidRawManifest({
    version: "2.1.0", liteJsBytes: bytes.length, liteJsHash: hash,
  }));
  const [asset] = manifest.stockfish[tierId].assets;
  const storage = new InMemoryCacheStorage();
  const cache = await storage.open("humblepawn-engines-v2.1.0");
  const deps = { cacheStorage: storage };
  const read = () => getCachedAssetBuffer(tierId, asset.role, { manifest, deps });

  // A valid older entry without custom metadata still works offline.
  await cache.put(asset.url, new Response(bytes));
  assert.deepEqual(new Uint8Array((await read()).buffer), bytes);
  const otherVersion = { ...manifest, manifestVersion: "2.1.1" };
  assert.equal(await getCachedAssetBuffer(tierId, asset.role, { manifest: otherVersion, deps }), null);

  const changed = bytes.slice();
  changed[0] ^= 1;
  const headers = { "X-HumblePawn-Sha256": hash };
  for (const response of [
    new Response(changed, { headers }),
    new Response(bytes.slice(1)),
    new Response(bytes, { headers: { "X-HumblePawn-Sha256": await sha256OfBytes(changed) } }),
  ]) {
    await cache.put(asset.url, response);
    await assert.rejects(read, ChecksumMismatchError);
    assert.equal(await cache.match(asset.url), undefined);
  }
});

test("cache readiness and status reject corrupt entries before reuse", async () => {
  const tierId = "stockfish-19-lite-single";
  const worker = new Uint8Array([1, 2]);
  const wasm = new Uint8Array([3, 4]);
  const manifest = parseEngineManifest(buildValidRawManifest({
    version: "2.2.0",
    liteJsBytes: worker.length, liteJsHash: await sha256OfBytes(worker),
    liteWasmBytes: wasm.length, liteWasmHash: await sha256OfBytes(wasm),
  }));
  const storage = new InMemoryCacheStorage();
  const cache = await storage.open("humblepawn-engines-v2.2.0");
  const [jsAsset, wasmAsset] = manifest.stockfish[tierId].assets;
  const deps = { cacheStorage: storage };
  await cache.put(jsAsset.url, new Response(worker));
  await cache.put(wasmAsset.url, new Response(wasm));
  assert.equal((await ensureEngineCached(tierId, undefined, { manifest, deps })).fromCache, true);

  const corrupt = new Response(worker, { headers: { "X-HumblePawn-Sha256": wasmAsset.sha256 } });
  await cache.put(wasmAsset.url, corrupt.clone());
  await assert.rejects(ensureEngineCached(tierId, undefined, { manifest, deps }), ChecksumMismatchError);
  assert.equal(await cache.match(wasmAsset.url), undefined);
  await cache.put(wasmAsset.url, corrupt);
  const status = await getCachedEngineStatus(manifest, deps);
  assert.equal(status.tiers[tierId].cached, false);
  assert.deepEqual(status.tiers[tierId].missingAssets, [wasmAsset.fileName]);
  assert.equal(status.totalCachedBytes, worker.length);
  assert.equal(await cache.match(wasmAsset.url), undefined);
});

test("ensureEngineCached rejects SHA-256 mismatch and aborts without poisoning Cache API", async () => {
  resetCachedManifestForTests();
  const encoder = new TextEncoder();
  const goodJs = encoder.encode("console.log('expected');");
  const badJs = encoder.encode("console.log('tampered');");
  const goodHash = await sha256OfBytes(goodJs);
  const wasmBytes = new Uint8Array([0, 97, 115, 109]);
  const wasmHash = await sha256OfBytes(wasmBytes);

  const manifest = parseEngineManifest(
    buildValidRawManifest({
      version: "3.0.0",
      liteJsBytes: goodJs.byteLength,
      liteJsHash: goodHash,
      liteWasmBytes: wasmBytes.byteLength,
      liteWasmHash: wasmHash,
    }),
  );

  const storage = new InMemoryCacheStorage();
  const fetchBad = async () =>
    makeStreamingResponse([badJs], {
      contentType: "text/javascript",
      totalLength: badJs.byteLength,
    });

  await assert.rejects(
    () =>
      ensureEngineCached("stockfish-19-lite-single", undefined, {
        manifest,
        deps: { cacheStorage: storage, fetchImpl: fetchBad },
      }),
    ChecksumMismatchError,
  );

  const statusAfterMismatch = await getCachedEngineStatus(manifest, { cacheStorage: storage });
  assert.equal(statusAfterMismatch.totalCachedBytes, 0);
  assert.equal(statusAfterMismatch.tiers["stockfish-19-lite-single"].cached, false);

  const controller = new AbortController();
  controller.abort();
  await assert.rejects(
    () =>
      ensureEngineCached("stockfish-19-lite-single", undefined, {
        manifest,
        signal: controller.signal,
        deps: {
          cacheStorage: storage,
          fetchImpl: async () => makeStreamingResponse([goodJs]),
        },
      }),
    /Abort/i,
  );
  const statusAfterAbort = await getCachedEngineStatus(manifest, { cacheStorage: storage });
  assert.equal(statusAfterAbort.totalCachedBytes, 0);
});

test("ensureEngineCached gates >25 MB tiers behind opt-in and checks storage quota", async () => {
  resetCachedManifestForTests();
  const manifest = parseEngineManifest(buildValidRawManifest({ version: "4.0.0" }));
  const storage = new InMemoryCacheStorage();

  await assert.rejects(
    () =>
      ensureEngineCached("stockfish-19-single", undefined, {
        manifest,
        allowHeavyDownload: false,
        deps: {
          cacheStorage: storage,
          fetchImpl: async () => {
            throw new Error("Should not fetch without opt-in");
          },
        },
      }),
    HeavyDownloadOptInRequiredError,
  );

  await assert.rejects(
    () =>
      ensureEngineCached("stockfish-19-single", undefined, {
        manifest,
        allowHeavyDownload: true,
        deps: {
          cacheStorage: storage,
          estimateStorage: async () => ({ quota: 50 * 1024 * 1024, usage: 30 * 1024 * 1024 }),
          fetchImpl: async () => {
            throw new Error("Should not fetch when quota is insufficient");
          },
        },
      }),
    InsufficientStorageError,
  );
});

test("verifyNoHeavyAssets rejects .wasm, .onnx, .nnue, and files over 2 MB", async () => {
  const tmpDir = await mkdtemp(path.join(os.tmpdir(), "humblepawn-guard-"));
  try {
    await writeFile(path.join(tmpDir, "app.js"), Buffer.alloc(1024, 65));
    const clean = await verifyNoHeavyAssets(tmpDir);
    assert.equal(clean.ok, true);

    await writeFile(path.join(tmpDir, "engine.wasm"), Buffer.alloc(64, 0));
    await writeFile(path.join(tmpDir, "model.onnx"), Buffer.alloc(64, 0));
    await writeFile(path.join(tmpDir, "net.nnue"), Buffer.alloc(64, 0));
    await writeFile(path.join(tmpDir, "huge.js"), Buffer.alloc(2_100_000, 65));

    const dirty = await verifyNoHeavyAssets(tmpDir);
    assert.equal(dirty.ok, false);
    assert.equal(dirty.violations.length, 4);
  } finally {
    await rm(tmpDir, { recursive: true, force: true });
  }
});

test("production assets cannot contain source maps, private links or storage files", async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "humblepawn-release-"));
  try {
    for (const name of [".env.local", "index.js.map", "coach.db-wal", "source.py"]) {
      await writeFile(path.join(dir, name), "");
    }
    await writeFile(path.join(dir, "index.js"), "https://github.com/release-test-owner/chess-coach");
    await writeFile(path.join(dir, "inline.js"), "//# sourceMappingURL=data:application/json;base64,");
    const result = await verifyNoHeavyAssets(dir);
    assert.equal(result.ok, false);
    assert.equal(result.violations.length, 6);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test("R2 manifest and engine asset fetches enforce mode=cors and credentials=omit", async () => {
  resetCachedManifestForTests();
  const encoder = new TextEncoder();
  const jsBytes = encoder.encode("self.postMessage('uciok');");
  const wasmBytes = new Uint8Array([0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00]);
  const jsHash = await sha256OfBytes(jsBytes);
  const wasmHash = await sha256OfBytes(wasmBytes);
  const rawManifest = buildValidRawManifest({
    version: "5.0.0",
    liteJsBytes: jsBytes.byteLength,
    liteJsHash: jsHash,
    liteWasmBytes: wasmBytes.byteLength,
    liteWasmHash: wasmHash,
  });

  const recordedInits = [];
  const fetchImpl = async (url, init) => {
    recordedInits.push({ url: String(url), init });
    if (String(url).endsWith("manifest.json")) {
      return new Response(JSON.stringify(rawManifest), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (String(url).endsWith(".js")) {
      return makeStreamingResponse([jsBytes], {
        contentType: "text/javascript",
        totalLength: jsBytes.byteLength,
      });
    }
    return makeStreamingResponse([wasmBytes], {
      contentType: "application/wasm",
      totalLength: wasmBytes.byteLength,
    });
  };

  const manifest = await fetchEngineManifest(
    "https://assets.humblepawn.org/engines/manifest.json",
    { fetchImpl },
  );
  await ensureEngineCached("stockfish-19-lite-single", undefined, {
    manifest,
    deps: { cacheStorage: new InMemoryCacheStorage(), fetchImpl },
  });

  assert.equal(recordedInits.length, 3);
  for (const call of recordedInits) {
    assert.equal(call.init?.mode, "cors", `Expected mode='cors' for ${call.url}`);
    assert.equal(
      call.init?.credentials,
      "omit",
      `Expected credentials='omit' for ${call.url}`,
    );
  }
});

// UCI wire simulation. The worker harness sends messages without an engine binary.
test("BrowserStockfishClient runs UCI handshake, parses MultiPV, selects MT only when isolated, and cleans up Blob URLs", async () => {
  resetCachedManifestForTests();
  const encoder = new TextEncoder();
  const jsBytes = encoder.encode("self.postMessage('uciok');");
  const wasmBytes = new Uint8Array([0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00]);
  const jsHash = await sha256OfBytes(jsBytes);
  const wasmHash = await sha256OfBytes(wasmBytes);
  const dummyHash = "a".repeat(64);
  const rawManifest = buildValidRawManifest({
    version: "6.0.0",
    liteJsBytes: jsBytes.byteLength,
    liteJsHash: jsHash,
    liteWasmBytes: wasmBytes.byteLength,
    liteWasmHash: wasmHash,
    singleTotalBytes: jsBytes.byteLength + wasmBytes.byteLength,
  });
  for (const id of ["stockfish-19-single", "stockfish-19"]) {
    rawManifest.stockfish[id].assets[0].sha256 = jsHash;
    rawManifest.stockfish[id].assets[1].sha256 = wasmHash;
  }
  assert.notEqual(dummyHash, jsHash);

  const storage = new InMemoryCacheStorage();
  const origCaches = globalThis.caches;
  const origFetch = globalThis.fetch;
  const origWorker = globalThis.Worker;
  const origCreateObj = URL.createObjectURL;
  const origRevokeObj = URL.revokeObjectURL;
  const origSelf = globalThis.self;

  const createdUrls = [];
  const revokedUrls = [];
  const spawnedWorkers = [];

  class FakeStockfishWorker {
    constructor(url, opts) {
      this.url = String(url);
      this.opts = opts;
      this.messages = [];
      this.terminated = false;
      this.onmessage = null;
      this.onerror = null;
      spawnedWorkers.push(this);
    }
    postMessage(msg) {
      this.messages.push(msg);
      if (msg === "uci") {
        queueMicrotask(() => this.onmessage?.({ data: "uciok" }));
      } else if (msg === "isready") {
        queueMicrotask(() => this.onmessage?.({ data: "readyok" }));
      } else if (typeof msg === "string" && msg.startsWith("go ")) {
        queueMicrotask(() => {
          this.onmessage?.({
            data: "info depth 10 multipv 1 score cp 42 pv e2e4 e7e5 g1f3",
          });
          this.onmessage?.({
            data: "info depth 10 multipv 2 score cp 18 pv d2d4 d7d5",
          });
          this.onmessage?.({ data: "bestmove e2e4" });
        });
      }
    }
    terminate() {
      this.terminated = true;
    }
  }

  globalThis.caches = storage;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.endsWith("manifest.json")) {
      return new Response(JSON.stringify(rawManifest), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (u.endsWith(".js")) {
      return makeStreamingResponse([jsBytes], {
        contentType: "text/javascript",
        totalLength: jsBytes.byteLength,
      });
    }
    return makeStreamingResponse([wasmBytes], {
      contentType: "application/wasm",
      totalLength: wasmBytes.byteLength,
    });
  };
  globalThis.Worker = FakeStockfishWorker;
  URL.createObjectURL = () => {
    const id = `blob:test-${createdUrls.length + 1}`;
    createdUrls.push(id);
    return id;
  };
  URL.revokeObjectURL = (url) => {
    revokedUrls.push(String(url));
  };

  try {
    globalThis.self = { crossOriginIsolated: false };
    const sf = new BrowserStockfishClient();
    const tierSingle = await sf.load({ tierChoice: "full", allowHeavyDownload: true });
    assert.equal(tierSingle, "stockfish-19-single");

    const startFen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
    const result = await sf.analyzeFen(startFen, { depth: 10, multipv: 2 });
    assert.equal(result.bestMove, "e2e4");
    assert.equal(result.lines.length, 2);
    assert.equal(result.lines[0].cp, 42);

    // Switching to isolated multi-threaded tier must terminate previous worker and revoke Blob URLs.
    globalThis.self = { crossOriginIsolated: true };
    const tierMt = await sf.load({ tierChoice: "full", allowHeavyDownload: true });
    assert.equal(tierMt, "stockfish-19");
    assert.equal(spawnedWorkers[0].terminated, true);
    assert.equal(revokedUrls.length, 3);

    // Terminate rejects in-flight waiters cleanly instead of hanging.
    const playMoveHigh = await sf.playLimitedMove(startFen, 1800, { depth: 8, movetimeMs: 120 });
    assert.equal(playMoveHigh, "e2e4");
    assert.ok(spawnedWorkers[1].messages.includes("setoption name UCI_LimitStrength value true"));
    assert.ok(spawnedWorkers[1].messages.includes("setoption name UCI_Elo value 1800"));
    assert.equal(
      spawnedWorkers[1].messages.slice(-2).join("|"),
      "setoption name UCI_LimitStrength value false|setoption name Skill Level value 20",
    );
    const playMoveLow = await sf.playLimitedMove(startFen, 900, { depth: 6, movetimeMs: 100 });
    assert.equal(playMoveLow, "e2e4");
    assert.ok(spawnedWorkers[1].messages.includes("setoption name Skill Level value 5"));

    const pendingPromise = new Promise((resolve, reject) => {
      spawnedWorkers[1].postMessage = () => {};
      sf.analyzeFen(startFen, { depth: 20 }).then(resolve, reject);
    });
    sf.terminate();
    await assert.rejects(() => pendingPromise, /terminated/i);
    assert.equal(spawnedWorkers[1].terminated, true);
    assert.equal(revokedUrls.length, createdUrls.length);
  } finally {
    globalThis.caches = origCaches;
    globalThis.fetch = origFetch;
    globalThis.Worker = origWorker;
    URL.createObjectURL = origCreateObj;
    URL.revokeObjectURL = origRevokeObj;
    globalThis.self = origSelf;
  }
});

test("browserEngineController helpers, quota warnings, pref subscriptions, and lifecycle cleanup", async () => {
  const startFen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
  assert.equal(cpOrMateToWhiteWinPct(0, null, "w"), 50);
  assert.ok(cpOrMateToWhiteWinPct(100, null, "w") > 55);
  assert.ok(cpOrMateToWhiteWinPct(100, null, "b") < 45);
  assert.equal(cpOrMateToWhiteWinPct(null, 3, "b"), 0);
  assert.equal(formatEngineScore(120, null, "w"), "+1.20");
  assert.equal(formatEngineScore(120, null, "b"), "-1.20");
  assert.equal(formatEngineScore(null, -2, "w"), "-M2");
  assert.deepEqual(formatPvToSan(startFen, ["e2e4", "e7e5", "g1f3"]), ["e4", "e5", "Nf3"]);

  assert.equal(evaluateHeavyTierWarning("stockfish-19-lite-single", false, null), null);
  const heavy = evaluateHeavyTierWarning("stockfish-19-single", false, {
    available: true,
    quotaBytes: 50 * 1024 * 1024,
    usageBytes: 0,
    freeBytes: 50 * 1024 * 1024,
  });
  assert.ok(heavy?.requiresOptIn);
  assert.ok(heavy?.lowQuota);
  assert.equal(evaluateHeavyTierWarning("stockfish-19-single", true, null)?.requiresOptIn, false);

  const seenPrefs = [];
  const unsub = subscribeEnginePreferences((p) => seenPrefs.push(p));
  saveEnginePreferences({
    stockfishTier: "full",
    allowHeavyDownloads: true,
  });
  unsub();
  saveEnginePreferences({
    stockfishTier: "lite",
    allowHeavyDownloads: false,
  });
  assert.equal(seenPrefs.length, 1);
  assert.deepEqual(seenPrefs[0], {
    stockfishTier: "full",
    allowHeavyDownloads: true,
  });

  // Verify Stockfish controller terminates old client on tier switch and reports manifest errors.
  let sfTerminated = 0;
  let bannerErrors = [];
  const sfController = createStockfishSessionController({
    isCrossOriginIsolated: () => false,
    onErrorBanner: (tierId, label, msg) => bannerErrors.push({ tierId, label, msg }),
    clearBanner: () => {},
    createClient: () => ({
      getTierId: () => null,
      load: async ({ tierChoice }) => {
        if (tierChoice === "full") throw new Error("Manifest unreachable");
        return "stockfish-19-lite-single";
      },
      analyzeFen: async () => ({
        tierId: "stockfish-19-lite-single",
        bestMove: "e2e4",
        lines: [{ multipv: 1, depth: 8, cp: 30, mate: null, pv: ["e2e4", "e7e5"] }],
      }),
      stop: () => {},
      terminate: () => {
        sfTerminated += 1;
      },
    }),
  });
  const sfStates = [];
  await sfController.analyzePosition({
    fen: startFen,
    tierChoice: "lite",
    allowHeavyDownloads: false,
    onState: (s) => sfStates.push(s),
  });
  assert.equal(sfStates[sfStates.length - 1].status, "ready");
  await sfController.analyzePosition({
    fen: startFen,
    tierChoice: "full",
    allowHeavyDownloads: true,
    onState: (s) => sfStates.push(s),
  });
  assert.equal(sfTerminated, 1);
  assert.equal(sfStates[sfStates.length - 1].status, "error");
  assert.equal(bannerErrors.length, 1);
  sfController.dispose();
  assert.equal(sfTerminated, 2);
});
