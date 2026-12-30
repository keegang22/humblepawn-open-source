import assert from "node:assert/strict";
import test from "node:test";
import { gamePositions, toEvaluation } from "../browserEngine.ts";

test("positions cover the whole main line", () => {
  const positions = gamePositions("1. e4 e5 2. Nf3 *");
  assert.equal(positions.length, 4);
  assert.ok(positions[0].startsWith("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w"));
  assert.ok(positions[3].includes("5N2"));
});

test("evaluations keep one score per line, renumber ranks and cap the variation", () => {
  const evaluation = toEvaluation("fen", [
    { multipv: 1, depth: 0, cp: 5, mate: null, wdl: null, pv: ["e2e4"] },
    { multipv: 2, depth: 14, cp: null, mate: 3, wdl: [1000, 0, 0], pv: Array(20).fill("d2d4") },
  ]);
  assert.equal(evaluation.lines.length, 1);
  assert.deepEqual(
    { rank: evaluation.lines[0].multipv, mate: evaluation.lines[0].mate, plies: evaluation.lines[0].pv.length },
    { rank: 1, mate: 3, plies: 12 },
  );
  assert.equal("cp" in evaluation.lines[0], false);
  assert.equal(toEvaluation("fen", []), null);
});
