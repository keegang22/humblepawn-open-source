import assert from "node:assert/strict";
import test from "node:test";
import { soundFor } from "../moveSound.ts";

const START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
const AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1";

test("a move and its take-back make the move sound", () => {
  assert.equal(soundFor(START, AFTER_E4, false), "move");
  assert.equal(soundFor(AFTER_E4, START, false), "move");
});

test("a capture, including en passant, is distinct", () => {
  assert.equal(soundFor("4k3/8/8/3p4/4P3/8/8/4K3 w - - 0 1", "4k3/8/8/3P4/8/8/8/4K3 b - - 0 1", false), "capture");
  assert.equal(soundFor("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2", "4k3/8/3P4/8/8/8/8/4K3 b - - 0 2", false), "capture");
});

test("castling is one move and check outranks it", () => {
  const before = "4k3/8/8/8/8/8/8/4K2R w K - 0 1";
  const after = "4k3/8/8/8/8/8/8/5RK1 b - - 1 1";
  assert.equal(soundFor(before, after, false), "move");
  assert.equal(soundFor(before, after, true), "check");
});

test("jumping across a game or staying put is silent", () => {
  assert.equal(soundFor(START, "4k3/8/8/8/8/8/8/4K3 w - - 0 1", false), null);
  assert.equal(soundFor(START, START, false), null);
});
