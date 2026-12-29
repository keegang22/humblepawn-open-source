import assert from "node:assert/strict";
import test from "node:test";
import { fetchRecentLichessGames, importLichessArchive, lichessPreview } from "../lichess.ts";

const rows = Array.from({ length: 120 }, (_, i) => ({ id: `game${String(i).padStart(4, "0")}`, createdAt: 9000 - i }));
const ndjson = items => items.map(item => JSON.stringify(item) + "\n").join("");

function body(text, breakAfter) {
  const bytes = new TextEncoder().encode(text);
  let at = 0;
  return new ReadableStream({
    pull(controller) {
      if (breakAfter !== undefined && at >= breakAfter) return controller.error(new TypeError("network"));
      if (at >= bytes.length) return controller.close();
      controller.enqueue(bytes.slice(at, at += 97));
    },
  });
}

function harness(responses) {
  const log = { urls: [], waits: [], saved: [], status: [] };
  return {
    log,
    options: {
      signal: new AbortController().signal,
      fetcher: async url => { log.urls.push(new URL(url)); return responses.shift()(); },
      wait: async ms => { log.waits.push(ms); },
      save: async batch => {
        assert.ok(batch.length <= 50);
        log.saved.push(...batch.map(row => row.id));
        return { imported: batch.length, skipped: 0, failed: 0 };
      },
      onCounts() {}, onStatus: message => log.status.push(message),
    },
  };
}

test("one request covers the archive and split chunks parse", async () => {
  const { log, options } = harness([() => new Response(body(ndjson(rows)))]);
  const totals = await importLichessArchive("player", options);
  assert.deepEqual(totals, { imported: 120, skipped: 0, failed: 0 });
  assert.deepEqual(log.saved, rows.map(row => row.id));
  assert.equal(log.urls.length, 1);
  assert.equal(log.urls[0].searchParams.has("max"), false);
  assert.equal(log.status.at(-1), "Import complete");
});

test("a dropped stream resumes after the last saved batch without repeats", async () => {
  const text = ndjson(rows);
  const { log, options } = harness([
    () => new Response(body(text, ndjson(rows.slice(0, 70)).length)),
    () => new Response(body(ndjson(rows.slice(49)))),
  ]);
  const totals = await importLichessArchive("player", options);
  assert.equal(totals.imported, 120);
  assert.deepEqual(log.saved, rows.map(row => row.id));
  assert.equal(log.urls[1].searchParams.get("until"), String(rows[49].createdAt + 1));
});

test("rate limits wait a full minute and stop after three retries", async () => {
  const limited = () => new Response("", { status: 429 });
  const ok = harness([limited, () => new Response(body(ndjson(rows)))]);
  assert.equal((await importLichessArchive("player", ok.options)).imported, 120);
  assert.deepEqual(ok.log.waits, [60000]);
  const blocked = harness([limited, limited, limited, limited]);
  await assert.rejects(importLichessArchive("player", blocked.options), /HTTP 429/);
  assert.equal(blocked.log.waits.length, 3);
});

test("a missing account fails at once", async () => {
  const { log, options } = harness([() => new Response("", { status: 404 })]);
  await assert.rejects(importLichessArchive("nobody", options), /was not found/);
  assert.equal(log.waits.length, 0);
});

test("stopping saves nothing further", async () => {
  const controller = new AbortController();
  const { log, options } = harness([() => new Response(body(ndjson(rows)))]);
  await assert.rejects(importLichessArchive("player", {
    ...options, signal: controller.signal,
    save: async batch => { controller.abort(); return options.save(batch); },
  }), { name: "AbortError" });
  assert.equal(log.saved.length, 50);
  assert.equal(log.waits.length, 0);
});

test("recent games come from one bounded request and preview correctly", async () => {
  const row = {
    id: "Abcd1234", variant: "standard", createdAt: 1767225600000, moves: "f3 e5 g4 Qh4#",
    clock: { initial: 600, increment: 5 }, opening: { eco: "A00", name: "Barnes Opening" },
    pgn: '[White "Rival"]\n[Black "Hero"]\n[Result "0-1"]\n\n1. f3 e5 2. g4 Qh4# 0-1',
  };
  const urls = [];
  const games = await fetchRecentLichessGames("hero", 20, undefined, async url => {
    urls.push(new URL(url));
    return new Response(body(ndjson([row, { ...row, id: "Variant1", variant: "chess960" }])));
  });
  assert.deepEqual(games, [row]);
  assert.equal(urls.length, 1);
  assert.equal(urls[0].searchParams.get("max"), "20");
  const preview = lichessPreview(row, " HERO ");
  assert.deepEqual([preview.white, preview.black, preview.user_color, preview.result, preview.total_plies,
    preview.time_control, preview.created_at], ["Rival", "Hero", "black", "0-1", 4, "600+5", "2026-01-01T00:00:00.000Z"]);
  assert.equal(preview.lichess_row, row);
  await assert.rejects(fetchRecentLichessGames("hero", 20, undefined, async () => new Response("", { status: 429 })), /HTTP 429/);
});
