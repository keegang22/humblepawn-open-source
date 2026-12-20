// Pure TypeScript codec matching CSSLab/maia3 (v0.1.0) dataset.py and utils.py verbatim.

import { Chess } from "chess.js";

export const MAIA3_HISTORY_LENGTH = 8;
export const MAIA3_CHANNELS_PER_BOARD = 12;
export const MAIA3_INPUT_CHANNELS = MAIA3_HISTORY_LENGTH * MAIA3_CHANNELS_PER_BOARD + 1; // 97
export const MAIA3_SQUARES = 64;
export const MAIA3_MOVE_COUNT = 4352; // 4096 + 256 promotions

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

/**
 * Tokenize a single FEN into shape (64, 12) matching maia3.dataset.tokenize_board.
 * When it is Black's turn, the board is vertically mirrored and colors are swapped so
 * indices 0..5 always represent the side-to-move's pieces.
 */
export function tokenizeBoard(fen: string): Float32Array {
  const chess = new Chess(fen);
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
export function buildMaia3InputTensor(historyFens: readonly string[]): Float32Array {
  if (historyFens.length === 0) {
    throw new Error("At least one FEN is required to build a Maia-3 input tensor.");
  }
  const sliced = historyFens.slice(-MAIA3_HISTORY_LENGTH);
  const encoded = sliced.map((fen) => tokenizeBoard(fen));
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
  const chess = new Chess(fen);
  const turn = chess.turn();
  const moveToIndex = getMaia3MoveToIndex();
  const mask = new Uint8Array(MAIA3_MOVE_COUNT);
  let legalCount = 0;

  for (const mv of chess.moves({ verbose: true })) {
    const rawUci = `${mv.from}${mv.to}${mv.promotion ?? ""}`;
    const canonical = turn === "b" ? mirrorMoveUci(rawUci) : rawUci;
    const idx = moveToIndex.get(canonical);
    if (idx !== undefined && mask[idx] === 0) {
      mask[idx] = 1;
      legalCount += 1;
    }
  }
  return { mask, turn, legalCount };
}

function maskedSoftmaxEntries(
  logitsMove: ArrayLike<number>,
  legalMask: Uint8Array,
  turn: "w" | "b",
): Maia3PredictedMove[] {
  const allMoves = buildAllMaia3Moves();
  let maxLogit = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < MAIA3_MOVE_COUNT; i += 1) {
    if (legalMask[i] === 1 && logitsMove[i] > maxLogit) {
      maxLogit = logitsMove[i];
    }
  }
  if (!Number.isFinite(maxLogit)) return [];

  let sumExp = 0;
  const exps: Array<{ idx: number; exp: number }> = [];
  for (let i = 0; i < MAIA3_MOVE_COUNT; i += 1) {
    if (legalMask[i] !== 1) continue;
    const val = Math.exp(logitsMove[i] - maxLogit);
    exps.push({ idx: i, exp: val });
    sumExp += val;
  }
  if (sumExp <= 0) return [];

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
  const sorted = maskedSoftmaxEntries(logitsMove, legalMask, turn);
  return sorted.slice(0, Math.max(1, multipv));
}

export function sampleMoveFromLogits(
  logitsMove: ArrayLike<number>,
  legalMask: Uint8Array,
  turn: "w" | "b",
  temperature = 0.0,
  topP = 1.0,
  rng: () => number = Math.random,
): string | null {
  if (temperature <= 0) {
    const best = softmaxTopMoves(logitsMove, legalMask, turn, 1);
    return best[0]?.uci ?? null;
  }

  const allMoves = buildAllMaia3Moves();
  let maxLogit = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < MAIA3_MOVE_COUNT; i += 1) {
    if (legalMask[i] === 1) {
      const scaled = logitsMove[i] / temperature;
      if (scaled > maxLogit) maxLogit = scaled;
    }
  }
  if (!Number.isFinite(maxLogit)) return null;

  const entries: Array<{ uci: string; prob: number }> = [];
  let sumExp = 0;
  for (let i = 0; i < MAIA3_MOVE_COUNT; i += 1) {
    if (legalMask[i] !== 1) continue;
    const w = Math.exp(logitsMove[i] / temperature - maxLogit);
    entries.push({
      uci: turn === "b" ? mirrorMoveUci(allMoves[i]) : allMoves[i],
      prob: w,
    });
    sumExp += w;
  }
  if (sumExp <= 0 || entries.length === 0) return null;
  for (const item of entries) item.prob /= sumExp;
  entries.sort((a, b) => b.prob - a.prob);

  const clampedTopP = Math.max(0.01, Math.min(1.0, topP));
  let cumulative = 0;
  const kept: Array<{ uci: string; prob: number }> = [];
  for (let i = 0; i < entries.length; i += 1) {
    cumulative += entries[i].prob;
    if (i === 0 || cumulative <= clampedTopP) {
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
  const lossL = logitsValue[0] ?? 0;
  const drawL = logitsValue[1] ?? 0;
  const winL = logitsValue[2] ?? 0;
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
