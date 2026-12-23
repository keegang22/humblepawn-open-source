import assert from "node:assert/strict";
import test from "node:test";
import { Chess } from "chess.js";
import { Tensor } from "onnxruntime-web";
import { buildHistoryFensFromMoves } from "../browserEngineController.ts";
import {
  buildLegalMoveMask, buildMaia3InputTensor, maiaRating, mirrorMoveUci,
  readMaiaOutputs, sampleMoveFromLogits, softmaxMoveProbabilities, softmaxTopMoves, validateMaiaNames,
  wdlFromValueLogits,
} from "../chessMoveCodec.ts";

test("history and policy reject phantom moves before canonicalization", () => {
  for (const fen of [
    "4k3/8/8/8/8/8/8/4K3 w K - 0 1",
    "4k3/8/8/8/8/8/8/4K3 b q - 0 1",
    "4k3/8/8/3P4/8/8/8/4K3 w - e6 0 1",
    "4k3/8/8/8/3pP3/8/8/4K3 b - e3 1 1",
    "4k3/4p3/8/3Pp3/8/8/8/4K3 w - e6 0 1",
    "4k3/8/8/8/8/8/4R3/4K3 w - - 0 1",
  ]) {
    assert.throws(() => buildLegalMoveMask(fen));
    assert.throws(() => buildMaia3InputTensor([fen]));
  }
});

test("a pinned pawn cannot receive en passant mass, while a legal capture can", () => {
  for (const [rank, allowed] of [["r3pP1K", false], ["4pP1K", true]]) {
    const fen = `8/8/8/${rank}/8/8/8/3k4 w - e6 0 2`;
    const { mask, turn, legalCount } = buildLegalMoveMask(fen);
    const logits = new Float32Array(4352);
    const policy = softmaxMoveProbabilities(logits, mask, turn, ["f5e6"]);
    assert.equal(policy.f5e6, allowed ? 1 / legalCount : undefined);
    const moves = softmaxTopMoves(logits, mask, turn, 4352);
    assert.ok(Math.abs(moves.reduce((sum, move) => sum + move.probability, 0) - 1) < 1e-6);
  }
});

test("both castling sides and mirrored capture promotions retain their legal indices", () => {
  for (const turn of ["w", "b"]) {
    const { mask } = buildLegalMoveMask(`r3k2r/8/8/8/8/8/8/R3K2R ${turn} KQkq - 0 1`);
    assert.equal(mask[4 * 64 + 2], 1);
    assert.equal(mask[4 * 64 + 6], 1);
    const fen = turn === "w" ? "2r4k/3P4/8/8/8/8/8/4K3 w - - 0 1" : "4k3/8/8/8/8/8/3p4/2R4K b - - 0 1";
    const promotion = buildLegalMoveMask(fen);
    for (const [offset, piece] of [..."qrbn"].entries()) {
      const logits = new Float32Array(4352);
      logits[4096 + (3 * 8 + 2) * 4 + offset] = 10;
      assert.equal(sampleMoveFromLogits(logits, promotion.mask, turn), (turn === "w" ? "d7c8" : "d2c1") + piece);
    }
  }
});

test("a draw claim permits play but an automatic draw blocks policy and continuation", () => {
  const position = (clock) => `4k3/8/8/8/8/8/8/R3K3 w - - ${clock} 76`;
  for (const clock of [100, 149]) assert.ok(buildLegalMoveMask(position(clock)).legalCount > 0);
  for (const fen of [position(150), "4k3/8/8/8/8/8/8/4K3 w - - 0 1"]) {
    const { mask, legalCount } = buildLegalMoveMask(fen);
    assert.equal(legalCount, 0);
    assert.equal(mask.includes(1), false);
    const board = new Chess(fen);
    board.move("Kd1");
    assert.throws(() => buildMaia3InputTensor([fen, board.fen()]), /Discontinuous/);
  }
});

test("export names are order independent and all three FP32 heads are required", () => {
  const inputs = ["oppo_elos", "tokens", "self_elos"];
  const outputs = ["logits_value", "logits_ponder", "logits_move"];
  validateMaiaNames(inputs, outputs);
  assert.throws(() => validateMaiaNames([...inputs, "other"], outputs));
  assert.throws(() => validateMaiaNames(inputs, ["logits_move", "logits_value", "logits_value"]));
  const heads = {
    logits_value: new Tensor("float32", new Float32Array(3), [1, 3]),
    logits_ponder: new Tensor("float32", new Float32Array(1), [1]),
    logits_move: new Tensor("float32", new Float32Array(4352), [1, 4352]),
  };
  assert.equal(readMaiaOutputs(heads).moveLogits, heads.logits_move.data);
  for (const name of outputs) {
    assert.throws(() => readMaiaOutputs({ ...heads, [name]: undefined }));
    for (const bad of [NaN, Infinity, -Infinity]) {
      heads[name].data[0] = bad;
      assert.throws(() => readMaiaOutputs(heads));
      heads[name].data[0] = 0;
    }
  }
  for (const tensor of [
    new Tensor("float32", new Float32Array(3), [3]),
    new Tensor("float32", new Float32Array(3), [3, 1]),
    new Tensor("float32", new Float32Array(2), [1, 2]),
    new Tensor("float64", new Float64Array(3), [1, 3]),
  ]) assert.throws(() => readMaiaOutputs({ ...heads, logits_value: tensor }));
  for (const data of [[], [1, 2], [1, 2, NaN], [0, 1, 2, 3]]) {
    assert.throws(() => wdlFromValueLogits(data));
  }
  for (const rating of [-1, 2601, NaN, 12.5, Infinity, "1500"]) assert.throws(() => maiaRating(rating));
  assert.equal(maiaRating(2600), 2600n);
});

test("custom starts, chronological frames and full target identity", () => {
  const start = "7k/8/8/8/4p3/8/3P4/4K3 w - - 0 1";
  const board = new Chess(start);
  board.move("d4");
  const ep = board.fen();
  board.move("exd3");
  const history = buildHistoryFensFromMoves(["d2d4", "e4d3"], board.fen(), 8, start);
  assert.deepEqual(history, [start, ep, board.fen()]);
  const tokens = buildMaia3InputTensor(history, board.fen());
  assert.equal(tokens.length, 64 * 97);
  assert.equal(tokens[11 * 97], 1); // d2, earliest frame padded on the left
  assert.equal(tokens[36 * 97 + 6 * 12], 1); // e4 mirrored to e5 for the black mover
  assert.equal(tokens[19 * 97 + 7 * 12 + 6], 1); // d3 black pawn after en passant
  assert.deepEqual(buildHistoryFensFromMoves(["d2d4", "e4d3"], board.fen()), []);
  assert.deepEqual(buildHistoryFensFromMoves(["e2e4q"], start), []);
  for (const invalid of [[], [start, board.fen()], [ep, start], [start, start], [start.split(" ")[0]]]) {
    assert.throws(() => buildMaia3InputTensor(invalid));
  }
  assert.throws(() => buildMaia3InputTensor(history, ep));
  assert.throws(() => buildMaia3InputTensor(history, board.fen().replace(/2$/, "3")));
  const standard = buildHistoryFensFromMoves(["e2e4", "e7e5", "g1f3"], new Chess().fen());
  assert.equal(buildMaia3InputTensor(standard, standard.at(-1)).length, 64 * 97);
});

test("history window retains exactly the last eight legal frames and rejects terminal masks", () => {
  const moves = ["e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6", "b5a4", "g8f6", "e1g1"];
  const board = new Chess();
  const positions = [board.fen()];
  for (const move of moves) {
    board.move(move);
    positions.push(board.fen());
  }
  const history = buildHistoryFensFromMoves(moves, board.fen());
  assert.deepEqual(history, positions.slice(-8));
  assert.equal(buildMaia3InputTensor(history, board.fen()).length, 64 * 97);
  assert.throws(() => buildMaia3InputTensor(positions, board.fen()));
  const { mask, turn, legalCount } = buildLegalMoveMask("7k/6Q1/5K2/8/8/8/8/8 b - - 0 1");
  assert.equal(legalCount, 0);
  assert.throws(() => sampleMoveFromLogits(new Float32Array(4352), mask, turn));
});

test("both colors map all four promotions to the correct legal logits", () => {
  for (const fen of ["7k/3P4/8/8/8/8/8/4K3 w - - 0 1", "4k3/8/8/8/8/8/3p4/7K b - - 0 1"]) {
    const { mask, turn, legalCount } = buildLegalMoveMask(fen);
    assert.equal(legalCount, new Chess(fen).moves().length);
    const logits = new Float32Array(4352);
    logits[0] = 100; // illegal a1a1 must never win
    for (const [i, piece] of [..."qrbn"].entries()) {
      const index = 4096 + (3 * 8 + 3) * 4 + i;
      assert.equal(mask[index], 1);
      logits[index] = 10;
      const canonical = "d7d8" + piece;
      assert.equal(sampleMoveFromLogits(logits, mask, turn), turn === "w" ? canonical : mirrorMoveUci(canonical));
      logits[index] = 0;
    }
    assert.throws(() => softmaxTopMoves(logits.subarray(1), mask, turn));
    for (const bad of [mask.slice(1), new Uint8Array(4352), mask.slice().fill(2)]) {
      assert.throws(() => sampleMoveFromLogits(logits, bad, turn, 0.8));
    }
    logits[0] = Infinity;
    assert.throws(() => softmaxTopMoves(logits, mask, turn));
    assert.throws(() => sampleMoveFromLogits(logits, mask, turn, 0.8));
  }
});
