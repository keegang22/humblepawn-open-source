import assert from "node:assert/strict";
import test from "node:test";
import { Chess } from "chess.js";
import { coachingStateAt, getAnalyzedPly, moveCoachingKey } from "../moveCoaching.ts";

const board = new Chess();
const plies = ["e4", "e5", "Nf3"].map((san, i) => {
  const move = board.move(san);
  return { ply: i + 1, played_uci: move.lan, played_san: move.san, fen_before: move.before, fen_after: move.after };
});
const game = { game_id: "local", analyzed_at: "2026-12-23T00:00:00Z", is_analyzed: true, plies, critical_moments: [] };

test("offers coaching only on legal analyzed plies", () => {
  assert.equal(getAnalyzedPly(game, 1), plies[0]);
  assert.equal(getAnalyzedPly(game, 3), plies[2]);
  for (const ply of [0, -1, 1.1, 4]) assert.equal(moveCoachingKey(game, ply), null);
  assert.equal(getAnalyzedPly(null, 1), null);
  assert.equal(getAnalyzedPly({ ...game, is_analyzed: false }, 1), null);
});

test("answers and loading state stay on the requested game generation and ply", () => {
  const key = moveCoachingKey(game, 1);
  const previous = { pending: false, explanation: { intent_read: "You played e4." } };
  const state = { [key]: previous, [moveCoachingKey(game, 3)]: { pending: true } };
  assert.equal(coachingStateAt(state, game, 1), previous);
  assert.equal(coachingStateAt(state, game, 2), undefined);
  assert.equal(coachingStateAt(state, game, 3).pending, true);
  assert.equal(coachingStateAt(state, { ...game, game_id: "another" }, 1), undefined);
  assert.equal(coachingStateAt(state, { ...game, analyzed_at: "2026-12-23T00:01:00Z" }, 1), undefined);
  assert.deepEqual(game.critical_moments, []);
});
