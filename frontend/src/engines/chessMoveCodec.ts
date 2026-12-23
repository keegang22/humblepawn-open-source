// Pure TypeScript codec matching CSSLab/maia3 (v0.1.0) dataset.py and utils.py verbatim.

import { Chess, type Square } from "chess.js";

export const MAIA3_HISTORY_LENGTH = 8;
export const MAIA3_CHANNELS_PER_BOARD = 12;
export const MAIA3_INPUT_CHANNELS = MAIA3_HISTORY_LENGTH * MAIA3_CHANNELS_PER_BOARD + 1; // 97
export const MAIA3_SQUARES = 64;
export const MAIA3_MOVE_COUNT = 4352; // 4096 + 256 promotions

export function validateMaiaNames(inputs: readonly string[], outputs: readonly string[]): void {
  const matches = (names: readonly string[], expected: string[]) =>
    names.length === expected.length && expected.every((name) => names.includes(name));
  if (!matches(inputs, ["tokens", "self_elos", "oppo_elos"]) ||
      !matches(outputs, ["logits_move", "logits_value", "logits_ponder"])) {
    throw new Error("Unexpected Maia-3 model signature.");
  }
}

function validateVector(values: ArrayLike<number>, length: number): void {
  if (values.length !== length) throw new Error("Invalid Maia-3 vector length.");
  for (let i = 0; i < length; i++) {
    if (!Number.isFinite(values[i])) throw new Error("Nonfinite Maia-3 output.");
  }
}

export function readMaiaOutputs(outputs: Record<string, import("onnxruntime-web").Tensor>) {
  const read = (name: string, shape: number[]) => {
    const tensor = outputs[name];
    if (tensor?.type !== "float32" || tensor.dims.length !== shape.length ||
        shape.some((size, i) => tensor.dims[i] !== size) || !(tensor.data instanceof Float32Array)) {
      throw new Error("Invalid Maia-3 tensor: " + name);
    }
    validateVector(tensor.data, shape.reduce((a, b) => a * b, 1));
    return tensor.data;
  };
  read("logits_ponder", [1]);
  return { moveLogits: read("logits_move", [1, MAIA3_MOVE_COUNT]), valueLogits: read("logits_value", [1, 3]) };
}

export function maiaRating(value: number): bigint {
  if (!Number.isInteger(value) || value < 0 || value > 2600) {
    throw new Error("Maia-3 rating outside calibrated range.");
  }
  return BigInt(value);
}

const PIECE_INDEX: Record<string, number> = {
  p: 0,
  n: 1,
  b: 2,
  r: 3,
  q: 4,
  k: 5,
};

const FILES = "abcdefgh";
const PROMO_PIECES = ["q", "r", "b", "n"] as const;

export interface Maia3PredictedMove {
  uci: string;
  probability: number;
}

let cachedAllMoves: string[] | null = null;
let cachedMoveToIndex: Map<string, number> | null = null;

function squareIndex(file: number, rank: number): number {
  return rank * 8 + file;
}

function squareName(sq: number): string {
  const file = sq % 8;
  const rank = Math.floor(sq / 8);
  return `${FILES[file]}${rank + 1}`;
}

export function mirrorSquare(square: string): string {
  const file = square[0];
  const rank = String(9 - Number.parseInt(square[1], 10));
  return `${file}${rank}`;
}

export function mirrorMoveUci(uci: string): string {
  const from = mirrorSquare(uci.slice(0, 2));
  const to = mirrorSquare(uci.slice(2, 4));
  const promo = uci.length > 4 ? uci.slice(4) : "";
  return `${from}${to}${promo}`;
}

/**
 * Enumerate the exact 4352-move output vocabulary used by CSSLab/maia3.
 */
export function buildAllMaia3Moves(): string[] {
  if (cachedAllMoves) return cachedAllMoves;
  const moves: string[] = [];
  for (let from = 0; from < 64; from += 1) {
    const fromName = squareName(from);
    for (let to = 0; to < 64; to += 1) {
      moves.push(`${fromName}${squareName(to)}`);
    }
  }
  for (let fromFile = 0; fromFile < 8; fromFile += 1) {
    for (let toFile = 0; toFile < 8; toFile += 1) {
      for (const promo of PROMO_PIECES) {
        moves.push(`${FILES[fromFile]}7${FILES[toFile]}8${promo}`);
      }
    }
  }
  cachedAllMoves = moves;
  return moves;
}

export function getMaia3MoveToIndex(): Map<string, number> {
  if (cachedMoveToIndex) return cachedMoveToIndex;
  const map = new Map<string, number>();
  const all = buildAllMaia3Moves();
  for (let i = 0; i < all.length; i += 1) {
    map.set(all[i], i);
  }
  cachedMoveToIndex = map;
  return map;
}

// chess.js accepts some inconsistent rights and can then generate phantom moves.
function maiaPosition(fen: string): Chess {
  const fields = typeof fen === "string" ? fen.trim().split(/\s+/) : [];
  if (fields.length !== 6 || !fields.slice(4).every(
    (n) => /^\d+$/.test(n) && Number.isSafeInteger(Number(n)),
  )) throw new Error("Expected a complete Maia-3 position.");
  const board = new Chess(fields.join(" "));
  const [, , rights, ep, halfmove] = fields;
  for (const flag of rights) {
    if (flag === "-") break;
    const white = flag === flag.toUpperCase();
    const color = white ? "w" : "b";
    const king = board.get(white ? "e1" : "e8");
    const kingSide = flag.toLowerCase() === "k";
    const rook = board.get(white ? (kingSide ? "h1" : "a1") : (kingSide ? "h8" : "a8"));
    if (king?.type !== "k" || king.color !== color || rook?.type !== "r" || rook.color !== color) {
      throw new Error("Inconsistent Maia-3 castling rights.");
    }
  }
  if (ep !== "-") {
    const white = board.turn() === "w";
    const pawn = board.get((ep[0] + (white ? "5" : "4")) as Square);
    const origin = (ep[0] + (white ? "7" : "2")) as Square;
    if (pawn?.type !== "p" || pawn.color === board.turn() || board.get(ep as Square) ||
        board.get(origin) || Number(halfmove) !== 0) {
      throw new Error("Inconsistent Maia-3 en passant target.");
    }
  }
  const lastMover = board.turn() === "w" ? "b" : "w";
  if (board.isAttacked(board.findPiece({ type: "k", color: lastMover })[0], board.turn())) {
    throw new Error("Previous mover left their king in check.");
  }
  return board;
}

function automaticDraw(board: Chess): boolean {
  // A claimable 50-move draw still permits play. The 75-move rule ends it.
  return board.isInsufficientMaterial() || Number(board.fen().split(" ")[4]) >= 150;
}

/**
 * Tokenize a single FEN into shape (64, 12) matching maia3.dataset.tokenize_board.
 * When it is Black's turn, the board is vertically mirrored and colors are swapped so
 * indices 0..5 always represent the side-to-move's pieces.
 */
export function tokenizeBoard(fen: string): Float32Array {
  return encodeBoard(maiaPosition(fen));
}

function encodeBoard(chess: Chess): Float32Array {
  const mirror = chess.turn() === "b";
  const board = chess.board(); // [rank8..rank1][fileA..fileH]
  const out = new Float32Array(MAIA3_SQUARES * MAIA3_CHANNELS_PER_BOARD);

  for (let row = 0; row < 8; row += 1) {
    const whiteRank = 7 - row;
    for (let file = 0; file < 8; file += 1) {
      const piece = board[row][file];
      if (!piece) continue;
      const rank = mirror ? 7 - whiteRank : whiteRank;
      const sq = squareIndex(file, rank);
      const isOpponent = mirror ? piece.color === "w" : piece.color === "b";
      const channel = PIECE_INDEX[piece.type] + (isOpponent ? 6 : 0);
      out[sq * MAIA3_CHANNELS_PER_BOARD + channel] = 1.0;
    }
  }
  return out;
}

/**
 * Build flat Float32Array representing (1, 64, 97) matching maia3.dataset.get_historical_tokens.
 */
export function buildMaia3InputTensor(historyFens: readonly string[], targetFen?: string): Float32Array {
  if (!Array.isArray(historyFens) || !historyFens.length || historyFens.length > MAIA3_HISTORY_LENGTH) {
    throw new Error("Expected one to eight Maia-3 positions.");
  }
  const encoded: Float32Array[] = [];
  let previous: Chess | undefined;
  for (const fen of historyFens) {
    const current = maiaPosition(fen);
    const canonical = current.fen();
    if (previous && (automaticDraw(previous) ||
        !previous.moves({ verbose: true }).some((move) => move.after === canonical))) {
      throw new Error("Discontinuous Maia-3 history.");
    }
    encoded.push(encodeBoard(current));
    previous = current;
  }
  if (targetFen !== undefined && previous?.fen() !== maiaPosition(targetFen).fen()) {
    throw new Error("Maia-3 history does not match the requested position.");
  }
  const padCount = Math.max(0, MAIA3_HISTORY_LENGTH - encoded.length);
  const padded: Float32Array[] = [];
  for (let i = 0; i < padCount; i += 1) {
    padded.push(encoded[0]);
  }
  for (const item of encoded) {
    padded.push(item);
  }

  const tensor = new Float32Array(MAIA3_SQUARES * MAIA3_INPUT_CHANNELS);
  for (let sq = 0; sq < MAIA3_SQUARES; sq += 1) {
    const rowOffset = sq * MAIA3_INPUT_CHANNELS;
    for (let h = 0; h < MAIA3_HISTORY_LENGTH; h += 1) {
      const srcOffset = sq * MAIA3_CHANNELS_PER_BOARD;
      const dstOffset = rowOffset + h * MAIA3_CHANNELS_PER_BOARD;
      for (let c = 0; c < MAIA3_CHANNELS_PER_BOARD; c += 1) {
        tensor[dstOffset + c] = padded[h][srcOffset + c];
      }
    }
    // Channel 96 is clk_ponder / 100 (0.0 in non-clock inference).
    tensor[rowOffset + MAIA3_INPUT_CHANNELS - 1] = 0.0;
  }
  return tensor;
}

export function buildLegalMoveMask(fen: string): {
  mask: Uint8Array;
  turn: "w" | "b";
  legalCount: number;
} {
  const chess = maiaPosition(fen);
  const turn = chess.turn();
  const moveToIndex = getMaia3MoveToIndex();
  const mask = new Uint8Array(MAIA3_MOVE_COUNT);
  let legalCount = 0;
  if (automaticDraw(chess)) return { mask, turn, legalCount };

  for (const mv of chess.moves({ verbose: true })) {
    const rawUci = `${mv.from}${mv.to}${mv.promotion ?? ""}`;
    const canonical = turn === "b" ? mirrorMoveUci(rawUci) : rawUci;
    const idx = moveToIndex.get(canonical);
    if (idx === undefined || mask[idx] !== 0) throw new Error("Invalid Maia-3 move mapping.");
    mask[idx] = 1;
    legalCount += 1;
  }
  return { mask, turn, legalCount };
}

function validatePolicy(logits: ArrayLike<number>, mask: Uint8Array): void {
  validateVector(logits, MAIA3_MOVE_COUNT);
  if (!(mask instanceof Uint8Array) || mask.length !== MAIA3_MOVE_COUNT ||
      mask.some((bit) => bit > 1) || !mask.includes(1)) {
    throw new Error("Invalid or empty Maia-3 legal mask.");
  }
}

function maskedSoftmaxEntries(
  logitsMove: ArrayLike<number>,
  legalMask: Uint8Array,
  turn: "w" | "b",
): Maia3PredictedMove[] {
  validatePolicy(logitsMove, legalMask);
  const allMoves = buildAllMaia3Moves();
  let maxLogit = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < MAIA3_MOVE_COUNT; i += 1) {
    if (legalMask[i] === 1 && logitsMove[i] > maxLogit) {
      maxLogit = logitsMove[i];
    }
  }

  let sumExp = 0;
  const exps: Array<{ idx: number; exp: number }> = [];
  for (let i = 0; i < MAIA3_MOVE_COUNT; i += 1) {
    if (legalMask[i] !== 1) continue;
    const val = Math.exp(logitsMove[i] - maxLogit);
    exps.push({ idx: i, exp: val });
    sumExp += val;
  }

  return exps
    .map(({ idx, exp }) => ({
      uci: turn === "b" ? mirrorMoveUci(allMoves[idx]) : allMoves[idx],
      probability: exp / sumExp,
    }))
    .sort((a, b) => b.probability - a.probability);
}

export function softmaxTopMoves(
  logitsMove: ArrayLike<number>,
  legalMask: Uint8Array,
  turn: "w" | "b",
  multipv = 5,
): Maia3PredictedMove[] {
  if (!Number.isSafeInteger(multipv) || multipv < 1) throw new Error("Invalid Maia-3 multipv.");
  const sorted = maskedSoftmaxEntries(logitsMove, legalMask, turn);
  return sorted.slice(0, multipv);
}

/**
 * Extract exact full-softmax probabilities for specific legal UCI moves without top-k truncation.
 */
export function softmaxMoveProbabilities(
  logitsMove: ArrayLike<number>,
  legalMask: Uint8Array,
  turn: "w" | "b",
  queryMoves: readonly string[],
): Record<string, number> {
  const sorted = maskedSoftmaxEntries(logitsMove, legalMask, turn);
  const wanted = new Set(queryMoves.map((m) => m.trim().toLowerCase()).filter(Boolean));
  const result: Record<string, number> = {};
  for (const entry of sorted) {
    if (wanted.has(entry.uci)) {
      result[entry.uci] = entry.probability;
      if (Object.keys(result).length === wanted.size) break;
    }
  }
  return result;
}

export function sampleMoveFromLogits(
  logitsMove: ArrayLike<number>,
  legalMask: Uint8Array,
  turn: "w" | "b",
  temperature = 0.0,
  topP = 1.0,
  rng: () => number = Math.random,
): string | null {
  if (!Number.isFinite(temperature) || temperature < 0 || !Number.isFinite(topP) || topP <= 0 || topP > 1) {
    throw new Error("Invalid Maia-3 sampling parameters.");
  }
  if (temperature === 0) {
    const best = softmaxTopMoves(logitsMove, legalMask, turn, 1);
    return best[0]?.uci ?? null;
  }

  validatePolicy(logitsMove, legalMask);
  const allMoves = buildAllMaia3Moves();
  let maxLogit = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < MAIA3_MOVE_COUNT; i += 1) {
    if (legalMask[i] === 1) {
      if (logitsMove[i] > maxLogit) maxLogit = logitsMove[i];
    }
  }

  const entries: Array<{ uci: string; prob: number }> = [];
  let sumExp = 0;
  for (let i = 0; i < MAIA3_MOVE_COUNT; i += 1) {
    if (legalMask[i] !== 1) continue;
    const w = Math.exp((logitsMove[i] - maxLogit) / temperature);
    entries.push({
      uci: turn === "b" ? mirrorMoveUci(allMoves[i]) : allMoves[i],
      prob: w,
    });
    sumExp += w;
  }
  for (const item of entries) item.prob /= sumExp;
  entries.sort((a, b) => b.prob - a.prob);

  let cumulative = 0;
  const kept: Array<{ uci: string; prob: number }> = [];
  for (let i = 0; i < entries.length; i += 1) {
    cumulative += entries[i].prob;
    if (i === 0 || cumulative <= topP) {
      kept.push(entries[i]);
    } else {
      break;
    }
  }

  const keptTotal = kept.reduce((acc, item) => acc + item.prob, 0);
  const target = rng() * keptTotal;
  let acc = 0;
  for (const item of kept) {
    acc += item.prob;
    if (target <= acc) return item.uci;
  }
  return kept[kept.length - 1].uci;
}

/**
 * Convert Maia-3 value head logits [loss, draw, win] into UCI permille [win, draw, loss].
 */
export function wdlFromValueLogits(logitsValue: ArrayLike<number>): [number, number, number] {
  validateVector(logitsValue, 3);
  const lossL = logitsValue[0];
  const drawL = logitsValue[1];
  const winL = logitsValue[2];
  const m = Math.max(lossL, drawL, winL);
  const eLoss = Math.exp(lossL - m);
  const eDraw = Math.exp(drawL - m);
  const eWin = Math.exp(winL - m);
  const denom = eLoss + eDraw + eWin;
  const scaled = [(eWin / denom) * 1000, (eDraw / denom) * 1000, (eLoss / denom) * 1000];
  const ints = scaled.map((v) => Math.floor(v));
  const remainder = 1000 - (ints[0] + ints[1] + ints[2]);
  const order = [0, 1, 2].sort((a, b) => scaled[b] - ints[b] - (scaled[a] - ints[a]));
  for (let i = 0; i < Math.max(0, remainder); i += 1) {
    ints[order[i]] += 1;
  }
  return [ints[0], ints[1], ints[2]];
}
