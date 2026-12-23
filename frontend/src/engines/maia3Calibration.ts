// Pure client-side Maia-3 calibration helpers mirroring backend/app/analysis/dossier.py exactly.
// Zero approximations: uses exact full-softmax probabilities from Maia-3 paired with Stockfish Win%.

import { Chess } from "chess.js";
import type { CriticalMomentRecord } from "../types/api.ts";
import type { Maia3TierId } from "./manifest.ts";
import type { Maia3PredictionResult } from "./maia3Worker.ts";

export const HUMAN_BEST_WIN_PCT_TOLERANCE = 4.0;

export interface ClientMaiaCalibration {
  cacheKey: string;
  gameId: string;
  ply: number;
  userElo: number;
  tierId: Maia3TierId;
  provider: "webgpu" | "wasm";
  maiaBestMoveUci: string | null;
  maiaBestMoveSan: string | null;
  practicalTrapScore: number | null;
  humanBestMoveUci: string | null;
  humanBestMoveSan: string | null;
  humanBestMoveProb: number | null;
  bestMoveHumanProb: number | null;
  updatedAt: string;
}

function round4(value: number): number {
  return Math.round(value * 10_000) / 10_000;
}

function uciToSan(fen: string, uci: string): string | null {
  if (!uci || uci.length < 4) return null;
  try {
    const board = new Chess(fen);
    const move = board.move({
      from: uci.slice(0, 2),
      to: uci.slice(2, 4),
      promotion: uci.length >= 5 ? uci[4].toLowerCase() : undefined,
    });
    return move ? move.san : null;
  } catch {
    return null;
  }
}

export function isPositionGameOver(fen: string): boolean {
  try {
    const board = new Chess(fen);
    return board.isGameOver();
  } catch {
    return false;
  }
}

export function buildCalibrationKey(
  gameId: string,
  moment: CriticalMomentRecord,
  userElo: number,
  tierId: Maia3TierId,
): string {
  const refUci = moment.dossier?.refutation_lines?.[0]?.first_move_uci ?? "";
  return [
    gameId,
    String(moment.ply),
    String(Math.round(userElo)),
    tierId,
    moment.fen_before,
    moment.fen_after,
    moment.best_uci,
    refUci,
  ].join("|");
}

export function hasMissingMaiaFields(moment: CriticalMomentRecord): boolean {
  const dossier = moment.dossier;
  if (!dossier || dossier.is_book_position) return false;
  const needBefore =
    dossier.maia_best_move_uci == null ||
    dossier.human_best_move_uci == null ||
    dossier.human_best_move_prob == null ||
    dossier.best_move_human_prob == null;
  const needAfter =
    dossier.practical_trap_score == null &&
    dossier.refutation_lines.length > 0 &&
    !isPositionGameOver(moment.fen_after);
  return needBefore || needAfter;
}

export function collectBeforeQueryMoves(moment: CriticalMomentRecord): string[] {
  const moves = new Set<string>();
  if (moment.best_uci) moves.add(moment.best_uci.toLowerCase());
  for (const line of moment.dossier?.candidate_lines ?? []) {
    if (line.first_move_uci) moves.add(line.first_move_uci.toLowerCase());
  }
  return Array.from(moves);
}

export function getRefutationQueryMove(moment: CriticalMomentRecord): string | null {
  const ref = moment.dossier?.refutation_lines?.[0]?.first_move_uci;
  if (!ref || moment.dossier?.is_book_position || isPositionGameOver(moment.fen_after)) {
    return null;
  }
  return ref.toLowerCase();
}

function readExactProb(
  prediction: Maia3PredictionResult | null,
  uci: string,
): number | null {
  if (!prediction) return null;
  const target = uci.toLowerCase();
  const exact = prediction.moveProbabilities?.[target];
  if (typeof exact === "number" && Number.isFinite(exact)) {
    return exact;
  }
  const hit = prediction.topMoves.find((m) => m.uci.toLowerCase() === target);
  return hit && Number.isFinite(hit.probability) ? hit.probability : null;
}

/**
 * Derive exact Maia-3 human calibration matching backend/app/analysis/dossier.py rules.
 * Book positions strictly remain null.
 */
export function deriveClientMaiaCalibration(input: {
  gameId: string;
  moment: CriticalMomentRecord;
  userElo: number;
  tierId: Maia3TierId;
  beforePrediction: Maia3PredictionResult | null;
  afterPrediction: Maia3PredictionResult | null;
  nowIso?: string;
}): ClientMaiaCalibration | null {
  const { gameId, moment, userElo, tierId, beforePrediction, afterPrediction } = input;
  const dossier = moment.dossier;
  if (!dossier || dossier.is_book_position) return null;

  let maiaBestMoveUci = dossier.maia_best_move_uci;
  let maiaBestMoveSan = dossier.maia_best_move_san;
  let bestMoveHumanProb = dossier.best_move_human_prob;
  let humanBestMoveUci = dossier.human_best_move_uci;
  let humanBestMoveSan = dossier.human_best_move_san;
  let humanBestMoveProb = dossier.human_best_move_prob;
  let practicalTrapScore = dossier.practical_trap_score;

  if (beforePrediction && beforePrediction.topMoves.length > 0) {
    if (maiaBestMoveUci == null) {
      maiaBestMoveUci = beforePrediction.topMoves[0].uci;
      maiaBestMoveSan = uciToSan(moment.fen_before, maiaBestMoveUci) ?? maiaBestMoveUci;
    }

    const bestProb = readExactProb(beforePrediction, moment.best_uci);
    if (bestMoveHumanProb == null && bestProb !== null) {
      bestMoveHumanProb = round4(bestProb);
    }

    if (humanBestMoveUci == null) {
      const candidateLines = dossier.candidate_lines;
      if (candidateLines.length > 0) {
        const bestLine =
          candidateLines.find(
            (line) => line.first_move_uci.toLowerCase() === moment.best_uci.toLowerCase(),
          ) ?? candidateLines[0];
        const bestWinPct = bestLine.win_pct;
        const eligible = candidateLines.filter(
          (line) => bestWinPct - line.win_pct <= HUMAN_BEST_WIN_PCT_TOLERANCE,
        );
        const scored = eligible
          .map((line) => {
            const prob = readExactProb(beforePrediction, line.first_move_uci);
            return prob === null ? null : { prob, winPct: line.win_pct, rank: line.rank, line };
          })
          .filter((item): item is NonNullable<typeof item> => item !== null)
          .sort((a, b) => {
            if (b.prob !== a.prob) return b.prob - a.prob;
            if (b.winPct !== a.winPct) return b.winPct - a.winPct;
            return a.rank - b.rank;
          });
        if (scored.length > 0) {
          const chosen = scored[0];
          humanBestMoveUci = chosen.line.first_move_uci;
          humanBestMoveSan = chosen.line.first_move_san;
          humanBestMoveProb = round4(chosen.prob);
        }
      } else if (bestProb !== null) {
        humanBestMoveUci = moment.best_uci;
        humanBestMoveSan = moment.best_san;
        humanBestMoveProb = round4(bestProb);
      }
    }
  }

  const refUci = getRefutationQueryMove(moment);
  if (practicalTrapScore == null && refUci && afterPrediction) {
    const trapProb = readExactProb(afterPrediction, refUci);
    if (trapProb !== null) {
      practicalTrapScore = round4(trapProb);
    }
  }

  const provider = beforePrediction?.provider ?? afterPrediction?.provider;
  if (!provider) return null;

  return {
    cacheKey: buildCalibrationKey(gameId, moment, userElo, tierId),
    gameId,
    ply: moment.ply,
    userElo: Math.round(userElo),
    tierId,
    provider,
    maiaBestMoveUci,
    maiaBestMoveSan,
    practicalTrapScore,
    humanBestMoveUci,
    humanBestMoveSan,
    humanBestMoveProb,
    bestMoveHumanProb,
    updatedAt: input.nowIso ?? new Date().toISOString(),
  };
}

/**
 * Overlay device-local Maia-3 fields onto null dossier slots without altering Stockfish data.
 */
export function applyCalibrationToMoment(
  moment: CriticalMomentRecord,
  calibration: ClientMaiaCalibration | null | undefined,
): { moment: CriticalMomentRecord; onDeviceSource: { tierId: Maia3TierId; provider: "webgpu" | "wasm" } | null } {
  const dossier = moment.dossier;
  if (!calibration || !dossier || dossier.is_book_position) {
    return { moment, onDeviceSource: null };
  }
  const applied =
    (dossier.maia_best_move_uci == null && calibration.maiaBestMoveUci != null) ||
    (dossier.practical_trap_score == null && calibration.practicalTrapScore != null) ||
    (dossier.human_best_move_uci == null && calibration.humanBestMoveUci != null) ||
    (dossier.best_move_human_prob == null && calibration.bestMoveHumanProb != null);

  if (!applied) {
    return { moment, onDeviceSource: null };
  }

  return {
    moment: {
      ...moment,
      dossier: {
        ...dossier,
        maia_best_move_uci: dossier.maia_best_move_uci ?? calibration.maiaBestMoveUci,
        maia_best_move_san: dossier.maia_best_move_san ?? calibration.maiaBestMoveSan,
        practical_trap_score: dossier.practical_trap_score ?? calibration.practicalTrapScore,
        human_best_move_uci: dossier.human_best_move_uci ?? calibration.humanBestMoveUci,
        human_best_move_san: dossier.human_best_move_san ?? calibration.humanBestMoveSan,
        human_best_move_prob: dossier.human_best_move_prob ?? calibration.humanBestMoveProb,
        best_move_human_prob: dossier.best_move_human_prob ?? calibration.bestMoveHumanProb,
      },
    },
    onDeviceSource: {
      tierId: calibration.tierId,
      provider: calibration.provider,
    },
  };
}
