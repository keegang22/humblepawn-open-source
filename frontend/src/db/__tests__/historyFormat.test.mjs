import assert from "node:assert/strict";
import test, { before } from "node:test";
import { describeHistory, readHistoryFile } from "../historyFormat.ts";

before((context) => {
  context.diagnostic("Evidence: history-format unit tests using the production parser and archive fixtures");
});

function makeArchive(overrides = {}) {
  return {
    version: 1,
    user_id: "guest",
    username: "Guest",
    archived_at: "2026-12-19T12:00:00Z",
    games: [
      {
        game_id: "g-1",
        pgn: "1. e4 e5 2. Nf3 Nc6",
        is_seed: 0,
        is_ephemeral: 0,
      },
    ],
    analysis: [{ game_id: "g-1" }],
    moments: [{ game_id: "g-1", ply: 2 }],
    drills: [{ game_id: "g-1", ply: 2, fsrs_card_json: "{}" }],
    stats: { total_games_analyzed: 1 },
    ...overrides,
  };
}

test("readHistoryFile accepts schemaVersion 2 HistoryBackup, raw ChessHistoryArchive, and LegacyBackup", () => {
  const archive = makeArchive();
  const parsedRaw = readHistoryFile(archive);
  assert.deepEqual(describeHistory(parsedRaw), {
    name: "Guest",
    date: "2026-12-19T12:00:00Z",
    games: archive.games,
    analyses: 1,
    drills: 1,
  });

  const v2 = {
    schemaVersion: 2,
    exportedAt: "2026-12-19T12:05:00Z",
    deviceId: "dev-1",
    gameCount: 1,
    history: archive,
  };
  const parsedV2 = readHistoryFile(v2);
  assert.deepEqual(describeHistory(parsedV2), {
    name: "Guest",
    date: "2026-12-19T12:00:00Z",
    games: archive.games,
    analyses: 1,
    drills: 1,
  });

  const legacy = {
    schemaVersion: 1,
    exportedAt: "2026-12-18T12:00:00Z",
    deviceId: "dev-0",
    gameCount: 1,
    tables: {
      games: [{ gameUid: "u-1", pgn: "1. d4 d5" }],
      analyses: [{ gameUid: "u-1" }],
      coachCache: [],
      drillCards: [{ cardId: "c-1" }, { cardId: "c-2" }],
      leakSnapshots: [],
      syncMeta: [],
    },
  };
  const parsedLegacy = readHistoryFile(legacy);
  assert.deepEqual(describeHistory(parsedLegacy), {
    name: "Legacy backup",
    date: "2026-12-18T12:00:00Z",
    games: legacy.tables.games,
    analyses: 1,
    drills: 2,
  });
});

test("readHistoryFile rejects seed/ephemeral games, mismatched gameCount, and malformed fields", () => {
  assert.throws(
    () =>
      readHistoryFile(
        makeArchive({
          games: [{ game_id: "g-seed", pgn: "1. e4 e5", is_seed: 1, is_ephemeral: 0 }],
        }),
      ),
    /unsupported/i,
  );
  assert.throws(
    () =>
      readHistoryFile(
        makeArchive({
          games: [{ game_id: "g-eph", pgn: "1. e4 e5", is_seed: 0, is_ephemeral: 1 }],
        }),
      ),
    /unsupported/i,
  );
  assert.throws(
    () =>
      readHistoryFile({
        schemaVersion: 2,
        exportedAt: "2026-12-19T12:05:00Z",
        deviceId: "dev-1",
        gameCount: 99,
        history: makeArchive(),
      }),
    /unsupported/i,
  );
  assert.throws(
    () => readHistoryFile(makeArchive({ archived_at: "not-a-date" })),
    /unsupported/i,
  );
  assert.throws(
    () => readHistoryFile(makeArchive({ stats: { total_games_analyzed: 1.5 } })),
    /unsupported/i,
  );
  assert.throws(() => readHistoryFile({}), /unsupported/i);
});

test("readHistoryFile validates wrapped game flags and legacy table contents", () => {
  const wrap = (history) => ({
    schemaVersion: 2,
    exportedAt: "2026-12-19T12:05:00Z",
    deviceId: "dev-1",
    gameCount: history.games.length,
    history,
  });
  const archive = makeArchive();
  const flags = [
    { is_seed: 1, is_ephemeral: 0 },
    { is_seed: 0, is_ephemeral: 1 },
  ];
  for (const flag of flags) {
    assert.throws(() => readHistoryFile(wrap(makeArchive({
      games: [...archive.games, { game_id: "local-only", pgn: "1. d4 d5", ...flag }],
    }))), /unsupported/i);
  }

  const emptyTables = {
    games: [],
    analyses: [],
    coachCache: [],
    drillCards: [],
    leakSnapshots: [],
    syncMeta: [],
  };
  const empty = { ...wrap(makeArchive({ games: [] })), schemaVersion: 1, tables: emptyTables };
  assert.equal(describeHistory(readHistoryFile(empty)).games.length, 0);
  assert.throws(() => readHistoryFile({
    ...empty,
    gameCount: 1,
    tables: { ...emptyTables, games: [{ game_id: "archive-id", pgn: "1. e4 e5" }] },
  }), /unsupported/i);
  assert.throws(() => readHistoryFile({
    ...empty,
    tables: { ...emptyTables, drillCards: [null] },
  }), /unsupported/i);
});
