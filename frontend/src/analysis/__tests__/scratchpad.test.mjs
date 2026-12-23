import assert from "node:assert/strict";
import test from "node:test";
import { Chess } from "chess.js";
import { continueExploration, recordScratchpadPly } from "../scratchpad.ts";

function play(steps, index, san) {
  const base = steps[index];
  const board = new Chess(base.position.fen);
  const move = recordScratchpadPly(board.move(san, { strict: true }), index + 1);
  return continueExploration(steps, index, base, { position: { fen: board.fen() }, move });
}

test("scratchpad records legal SAN, UCI and before/after FEN for every ply", () => {
  const board = new Chess();
  const start = { position: { fen: board.fen() } };
  const first = play([start], 0, "e4");
  const second = play(first.steps, first.index, "e5");
  const third = play(second.steps, second.index, "Nf3");

  assert.equal(third.index, 3);
  assert.deepEqual(third.steps.slice(1).map(({ move }) => [move.ply, move.san, move.uci]), [
    [1, "e4", "e2e4"], [2, "e5", "e7e5"], [3, "Nf3", "g1f3"],
  ]);
  for (const { move } of third.steps.slice(1)) {
    assert.equal(board.fen(), move.fenBefore);
    board.move(move.san, { strict: true });
    assert.equal(board.fen(), move.fenAfter);
  }
  assert.throws(() => play(third.steps, third.index, "Ke1"), /Invalid move/);
});

test("replaying an existing move keeps the tail and choosing a different move replaces it", () => {
  const first = play([{ position: { fen: new Chess().fen() } }], 0, "d4");
  const second = play(first.steps, 1, "d5");
  const third = play(second.steps, 2, "c4");

  const same = play(third.steps, 1, "d5");
  assert.equal(same.index, 2);
  assert.strictEqual(same.steps, third.steps);

  const different = play(third.steps, 1, "Nf6");
  assert.equal(different.index, 2);
  assert.deepEqual(different.steps.slice(1).map(({ move }) => move.san), ["d4", "Nf6"]);
  assert.equal(third.steps.length, 4);
});

test("scratchpad preserves castling, en passant and promotion notation", () => {
  for (const [fen, san, uci] of [
    ["r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "O-O", "e1g1"],
    ["4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "exd6", "e5d6"],
    ["4k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a8=Q+", "a7a8q"],
  ]) {
    const result = play([{ position: { fen } }], 0, san);
    const { move, position } = result.steps[1];
    assert.deepEqual(move, { ply: 1, san, uci, fenBefore: fen, fenAfter: position.fen });
  }
});
