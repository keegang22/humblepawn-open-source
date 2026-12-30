/** Pure chess.js timeline replay, FEN-validated semantic arrow builders, formatting helpers, and Active Recall grading. */
import { Chess } from "chess.js";
import type { Square as Key } from "chess.js";
import type { DrawShape } from "../utils/boardInput";
import type {
  ArrowColor,
  BoardArrow,
  BoardStateRef,
  CitedVariation,
  CriticalMomentRecord,
  GameDetailResponse,
  MoveLabel,
  PlySummary,
  Side,
  WhatIfResponse,
} from "../types/api";

export interface ReplayedPosition {
  ply: number;
  fen: string;
  turn: Side;
  lastMove: [Key, Key] | undefined;
  check: boolean;
  inCheckmate: boolean;
  inStalemate: boolean;
  legalDests: Map<Key, Key[]>;
}

const STARTING_FEN = new Chess().fen();

/**
 * Split a UCI string like "e2e4" or "a7a8q" into source/destination/promotion.
 */
export function parseUci(
  uci: string | null | undefined,
): { from: Key; to: Key; promotion?: string } | null {
  if (!uci || uci.length < 4) return null;
  const from = uci.slice(0, 2);
  const to = uci.slice(2, 4);
  if (!/^[a-h][1-8]$/.test(from) || !/^[a-h][1-8]$/.test(to)) return null;
  const promotion = uci.length >= 5 ? uci[4] : undefined;
  return { from: from as Key, to: to as Key, promotion };
}

/**
 * Compute legal destination map from a chess.js instance for the board.
 */
export function computeLegalDests(chess: Chess): Map<Key, Key[]> {
  const dests = new Map<Key, Key[]>();
  const moves = chess.moves({ verbose: true });
  for (const move of moves) {
    const from = move.from as Key;
    const to = move.to as Key;
    const existing = dests.get(from);
    if (existing) {
      if (!existing.includes(to)) existing.push(to);
    } else {
      dests.set(from, [to]);
    }
  }
  return dests;
}

/**
 * Build an authoritative chess.js timeline (index 0 = start position, index N = after ply N)
 * strictly from the backend's ply list so board state never drifts from move list or graph.
 */
export function buildTimeline(plies: PlySummary[]): ReplayedPosition[] {
  // Honor custom starting FENs (e.g., seeded/excerpt positions) when provided by the backend.
  const chess = new Chess(plies[0]?.fen_before || undefined);
  const timeline: ReplayedPosition[] = [
    {
      ply: 0,
      fen: chess.fen(),
      turn: chess.turn() === "w" ? "white" : "black",
      lastMove: undefined,
      check: chess.isCheck(),
      inCheckmate: chess.isCheckmate(),
      inStalemate: chess.isStalemate(),
      legalDests: computeLegalDests(chess),
    },
  ];

  for (const plyItem of plies) {
    const parsed = parseUci(plyItem.played_uci);
    let moved = false;

    if (parsed) {
      try {
        const res = chess.move({
          from: parsed.from,
          to: parsed.to,
          promotion: parsed.promotion as "q" | "r" | "b" | "n" | undefined,
        });
        if (res) moved = true;
      } catch {
        moved = false;
      }
    }

    if (!moved) {
      try {
        const res = chess.move(plyItem.played_san);
        if (res) moved = true;
      } catch {
        moved = false;
      }
    }

    if (!moved) {
      // Fall back to the backend FEN only when both UCI and SAN fail to replay.
      if (!plyItem.fen_after) throw new Error(`Missing board after move ${plyItem.ply}.`);
      chess.load(plyItem.fen_after);
    }

    const lastMove: [Key, Key] | undefined = parsed
      ? [parsed.from, parsed.to]
      : undefined;

    timeline.push({
      ply: plyItem.ply,
      fen: chess.fen(),
      turn: chess.turn() === "w" ? "white" : "black",
      lastMove,
      check: chess.isCheck(),
      inCheckmate: chess.isCheckmate(),
      inStalemate: chess.isStalemate(),
      legalDests: computeLegalDests(chess),
    });
  }

  return timeline;
}

export function getStartingPosition(): ReplayedPosition {
  const chess = new Chess(STARTING_FEN);
  return {
    ply: 0,
    fen: chess.fen(),
    turn: "white",
    lastMove: undefined,
    check: false,
    inCheckmate: false,
    inStalemate: false,
    legalDests: computeLegalDests(chess),
  };
}

/**
 * Verify a candidate arrow is legal/occupied on the currently displayed FEN
 * before rendering it on the board so stale arrows never point from empty squares.
 */
function isArrowValidOnFen(fen: string, fromSq: string, toSq: string): boolean {
  if (!/^[a-h][1-8]$/.test(fromSq) || !/^[a-h][1-8]$/.test(toSq)) return false;
  if (fromSq === toSq) return false;
  try {
    const board = new Chess(fen);
    const piece = board.get(fromSq as Parameters<Chess["get"]>[0]);
    return piece !== undefined && piece !== null;
  } catch {
    return false;
  }
}

function isMoveLegalOnFen(fen: string, uci: string): boolean {
  const parsed = parseUci(uci);
  if (!parsed) return false;
  try {
    const board = new Chess(fen);
    const res = board.move({
      from: parsed.from,
      to: parsed.to,
      promotion: parsed.promotion as "q" | "r" | "b" | "n" | undefined,
    });
    return res !== null;
  } catch {
    return false;
  }
}

function mapArrowBrush(color: ArrowColor): "red" | "blue" | "green" {
  return color;
}

export interface ArrowVisibilityOptions {
  showRed: boolean;
  showBlue: boolean;
  showGreen: boolean;
}

/**
 * Derive semantic board arrows (red = threat, blue = plan, green = best move)
 * strictly matching the currently rendered FEN.
 */
export function buildSemanticArrows(
  game: GameDetailResponse | null,
  currentPly: number,
  displayedFen: string,
  visibility: ArrowVisibilityOptions = {
    showRed: true,
    showBlue: true,
    showGreen: true,
  },
): DrawShape[] {
  if (!game || !game.is_analyzed) return [];

  const shapes: DrawShape[] = [];
  const seen = new Set<string>();

  const pushArrow = (
    fromSq: string,
    toSq: string,
    color: ArrowColor,
    requirePiece = true,
  ) => {
    if (color === "red" && !visibility.showRed) return;
    if (color === "blue" && !visibility.showBlue) return;
    if (color === "green" && !visibility.showGreen) return;
    if (fromSq === toSq) return;
    const key = `${fromSq}-${toSq}-${color}`;
    if (seen.has(key)) return;
    if (requirePiece && !isArrowValidOnFen(displayedFen, fromSq, toSq)) return;
    seen.add(key);
    shapes.push({
      orig: fromSq as Key,
      dest: toSq as Key,
      brush: mapArrowBrush(color),
    });
  };

  const momentMap = new Map<number, CriticalMomentRecord>();
  for (const cm of game.critical_moments) {
    momentMap.set(cm.ply, cm);
  }

  // 1. Arrows tied to board_after of currentPly (threat / refutation / plan).
  if (currentPly >= 1) {
    const cmAfter = momentMap.get(currentPly);
    if (cmAfter?.coaching?.arrows?.length) {
      for (const arrow of cmAfter.coaching.arrows) {
        if (arrow.board_state === "after") {
          pushArrow(arrow.from_sq, arrow.to_sq, arrow.color);
        }
      }
    }

    // Fallback deterministic red threat arrow from Stockfish refutation line on board_after.
    if (cmAfter && visibility.showRed) {
      const hasRed = shapes.some((s) => s.brush === "red");
      const refutationUci = cmAfter.dossier?.refutation_lines?.[0]?.first_move_uci;
      if (!hasRed && refutationUci && isMoveLegalOnFen(displayedFen, refutationUci)) {
        const parsed = parseUci(refutationUci);
        if (parsed) {
          pushArrow(parsed.from, parsed.to, "red", true);
        }
      }
    }
  }

  // 2. Arrows tied to board_before of the upcoming ply (green best move + blue plan).
  const nextPlySummary = game.plies.find((p) => p.ply === currentPly + 1);
  const cmBeforeNext = momentMap.get(currentPly + 1);

  if (cmBeforeNext?.coaching?.arrows?.length) {
    for (const arrow of cmBeforeNext.coaching.arrows) {
      if (arrow.board_state === "before") {
        pushArrow(arrow.from_sq, arrow.to_sq, arrow.color);
      }
    }
  }

  // Show green recommended move whenever upcoming ply differs from Stockfish #1.
  if (
    visibility.showGreen &&
    nextPlySummary?.best_uci &&
    (nextPlySummary.is_critical ||
      nextPlySummary.label === "inaccuracy" ||
      nextPlySummary.label === "mistake" ||
      nextPlySummary.label === "blunder") &&
    nextPlySummary.best_uci !== nextPlySummary.played_uci &&
    isMoveLegalOnFen(displayedFen, nextPlySummary.best_uci)
  ) {
    const parsed = parseUci(nextPlySummary.best_uci);
    if (parsed) {
      pushArrow(parsed.from, parsed.to, "green", true);
    }
  }

  return shapes;
}

export interface LabelMeta {
  label: MoveLabel;
  shortName: string;
  symbol: string;
  badgeClass: string;
  dotColor: string;
  textClass: string;
}

// Chess.com's API rules protect its move labels and glyph art. Keep these names and colors distinct from its set.
export const MOVE_LABEL_META: Record<MoveLabel, LabelMeta> = {
  brilliant: {
    label: "brilliant",
    shortName: "Sound sacrifice",
    symbol: "!!",
    badgeClass:
      "bg-violet-100 text-violet-900 border border-violet-400 dark:bg-violet-500/15 dark:text-violet-300 dark:border-violet-400/40",
    dotColor: "#a78bfa",
    textClass: "text-violet-800 dark:text-violet-300",
  },
  great: {
    label: "great",
    shortName: "Only move",
    symbol: "!",
    badgeClass:
      "bg-emerald-100 text-emerald-900 border border-emerald-400 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-400/40",
    dotColor: "#10b981",
    textClass: "text-emerald-800 dark:text-emerald-300",
  },
  best: {
    label: "best",
    shortName: "Best",
    symbol: "",
    badgeClass:
      "bg-emerald-100 text-emerald-900 border border-emerald-400 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-400/30",
    dotColor: "#34d399",
    textClass: "text-emerald-800 dark:text-emerald-400",
  },
  good: {
    label: "good",
    shortName: "Good",
    symbol: "",
    badgeClass:
      "bg-teal-100 text-teal-900 border border-teal-400 dark:bg-teal-500/10 dark:text-teal-300 dark:border-teal-400/20",
    dotColor: "#2dd4bf",
    textClass: "text-teal-800 dark:text-teal-400",
  },
  inaccuracy: {
    label: "inaccuracy",
    shortName: "Inaccuracy",
    symbol: "?!",
    badgeClass:
      "bg-amber-100 text-amber-900 border border-amber-400 dark:bg-amber-500/15 dark:text-amber-300 dark:border-amber-400/45",
    dotColor: "#facc15",
    textClass: "text-amber-800 dark:text-amber-400",
  },
  mistake: {
    label: "mistake",
    shortName: "Mistake",
    symbol: "?",
    badgeClass:
      "bg-orange-100 text-orange-800 border border-orange-400 dark:bg-orange-500/15 dark:text-orange-400 dark:border-orange-400/45",
    dotColor: "#fb923c",
    textClass: "text-orange-800 dark:text-orange-400",
  },
  blunder: {
    label: "blunder",
    shortName: "Blunder",
    symbol: "??",
    badgeClass:
      "bg-rose-100 text-rose-900 border border-rose-400 dark:bg-rose-500/20 dark:text-rose-300 dark:border-rose-400/50",
    dotColor: "#f87171",
    textClass: "text-rose-800 dark:text-rose-400",
  },
};

export function getDisplaySymbol(
  label: MoveLabel | null | undefined,
  symbol?: string,
): string {
  if (symbol && symbol.trim()) return symbol.trim();
  if (!label) return "";
  return MOVE_LABEL_META[label]?.symbol ?? "";
}

export function formatWinPct(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value.toFixed(1)}%`;
}

export function formatAccuracy(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value.toFixed(1)}`;
}

export function formatClock(seconds: number | null | undefined): string | null {
  if (seconds === null || seconds === undefined || seconds < 0) return null;
  const total = Math.floor(seconds);
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  if (mins >= 60) {
    const hrs = Math.floor(mins / 60);
    const remMins = mins % 60;
    return `${hrs}:${String(remMins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function formatUsd(value: number): string {
  if (value > 0 && value < 0.001) {
    return `$${value.toFixed(4)}`;
  }
  if (value >= 0.001 && value < 0.01) {
    return `$${value.toFixed(3)}`;
  }
  return `$${value.toFixed(2)}`;
}

export function formatShortDate(iso: string): string {
  try {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso.slice(0, 10);
    return date.toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
    });
  } catch {
    return iso.slice(0, 10);
  }
}

export interface MovePair {
  moveNumber: number;
  white?: PlySummary;
  black?: PlySummary;
}

export function groupPliesIntoPairs(plies: PlySummary[]): MovePair[] {
  const pairs: MovePair[] = [];
  for (let i = 0; i < plies.length; i += 2) {
    pairs.push({
      moveNumber: Math.floor(i / 2) + 1,
      white: plies[i],
      black: plies[i + 1],
    });
  }
  return pairs;
}

export interface LabelCounts {
  brilliant: number;
  great: number;
  best: number;
  good: number;
  inaccuracy: number;
  mistake: number;
  blunder: number;
}

export function countLabelsForSide(
  plies: PlySummary[],
  side: Side,
): LabelCounts {
  const counts: LabelCounts = {
    brilliant: 0,
    great: 0,
    best: 0,
    good: 0,
    inaccuracy: 0,
    mistake: 0,
    blunder: 0,
  };
  for (const p of plies) {
    if (p.mover === side && p.label) {
      counts[p.label] += 1;
    }
  }
  return counts;
}

export interface VariationPlaybackState {
  source: "coaching" | "what_if";
  sourceKey: string;
  variationIndex: number;
  baseFen: string;
  basePly: number;
  boardState: BoardStateRef;
  purpose: CitedVariation["purpose"];
  movesSan: string[];
  stepIndex: number; // -1 = base position, 0..movesSan.length-1 = after movesSan[stepIndex]
  positions: ReplayedPosition[]; // index 0 = base position, index i+1 = after movesSan[i]
}

export function buildPositionFromFen(
  fen: string,
  ply: number,
  lastMove?: [Key, Key],
): ReplayedPosition | null {
  try {
    const chess = new Chess(fen);
    return {
      ply,
      fen: chess.fen(),
      turn: chess.turn() === "w" ? "white" : "black",
      lastMove,
      check: chess.isCheck(),
      inCheckmate: chess.isCheckmate(),
      inStalemate: chess.isStalemate(),
      legalDests: computeLegalDests(chess),
    };
  } catch {
    return null;
  }
}

/**
 * Step a chess.js board through a cited SAN variation from baseFen.
 * Stops cleanly if any SAN token cannot be played so board state stays valid.
 */
export function buildVariationPositions(
  baseFen: string,
  basePly: number,
  movesSan: string[],
): { positions: ReplayedPosition[]; validMovesSan: string[] } {
  let chess: Chess;
  try {
    chess = new Chess(baseFen);
  } catch {
    return { positions: [], validMovesSan: [] };
  }

  const positions: ReplayedPosition[] = [
    {
      ply: basePly,
      fen: chess.fen(),
      turn: chess.turn() === "w" ? "white" : "black",
      lastMove: undefined,
      check: chess.isCheck(),
      inCheckmate: chess.isCheckmate(),
      inStalemate: chess.isStalemate(),
      legalDests: computeLegalDests(chess),
    },
  ];
  const validMovesSan: string[] = [];

  for (let i = 0; i < movesSan.length; i += 1) {
    const san = movesSan[i];
    try {
      const move = chess.move(san);
      if (!move) break;
      validMovesSan.push(move.san);
      positions.push({
        ply: basePly + i + 1,
        fen: chess.fen(),
        turn: chess.turn() === "w" ? "white" : "black",
        lastMove: [move.from as Key, move.to as Key],
        check: chess.isCheck(),
        inCheckmate: chess.isCheckmate(),
        inStalemate: chess.isStalemate(),
        legalDests: computeLegalDests(chess),
      });
    } catch {
      break;
    }
  }

  return { positions, validMovesSan };
}

function appendValidatedArrows(
  shapes: DrawShape[],
  seen: Set<string>,
  arrows: BoardArrow[],
  targetBoardState: BoardStateRef,
  displayedFen: string,
  visibility: ArrowVisibilityOptions,
): void {
  for (const arrow of arrows) {
    if (arrow.board_state !== targetBoardState) continue;
    if (arrow.color === "red" && !visibility.showRed) continue;
    if (arrow.color === "blue" && !visibility.showBlue) continue;
    if (arrow.color === "green" && !visibility.showGreen) continue;
    if (arrow.from_sq === arrow.to_sq) continue;
    const key = `${arrow.from_sq}-${arrow.to_sq}-${arrow.color}`;
    if (seen.has(key)) continue;
    if (!isArrowValidOnFen(displayedFen, arrow.from_sq, arrow.to_sq)) continue;
    seen.add(key);
    shapes.push({
      orig: arrow.from_sq as Key,
      dest: arrow.to_sq as Key,
      brush: mapArrowBrush(arrow.color),
    });
  }
}

/**
 * Render semantic arrows for a single CriticalMomentRecord bound explicitly to
 * board_state ("before" or "after") and verified against displayedFen.
 */
export function buildArrowsForMoment(
  moment: CriticalMomentRecord | null,
  boardState: BoardStateRef,
  displayedFen: string,
  visibility: ArrowVisibilityOptions,
  userAttemptUci?: string | null,
): DrawShape[] {
  if (!moment) return [];
  const shapes: DrawShape[] = [];
  const seen = new Set<string>();

  if (moment.coaching?.arrows?.length) {
    appendValidatedArrows(
      shapes,
      seen,
      moment.coaching.arrows,
      boardState,
      displayedFen,
      visibility,
    );
  }

  if (boardState === "before" && visibility.showGreen) {
    const hasGreen = shapes.some((s) => s.brush === "green");
    if (
      !hasGreen &&
      moment.best_uci &&
      moment.best_uci !== moment.played_uci &&
      isMoveLegalOnFen(displayedFen, moment.best_uci)
    ) {
      const parsed = parseUci(moment.best_uci);
      if (parsed) {
        const key = `${parsed.from}-${parsed.to}-green`;
        if (!seen.has(key)) {
          seen.add(key);
          shapes.push({ orig: parsed.from, dest: parsed.to, brush: "green" });
        }
      }
    }
  }

  if (boardState === "after" && visibility.showRed) {
    const hasRed = shapes.some((s) => s.brush === "red");
    const refutationUci = moment.dossier?.refutation_lines?.[0]?.first_move_uci;
    if (!hasRed && refutationUci && isMoveLegalOnFen(displayedFen, refutationUci)) {
      const parsed = parseUci(refutationUci);
      if (parsed) {
        const key = `${parsed.from}-${parsed.to}-red`;
        if (!seen.has(key)) {
          seen.add(key);
          shapes.push({ orig: parsed.from, dest: parsed.to, brush: "red" });
        }
      }
    }
  }

  // Highlight user's Active Recall guess in yellow when it differed from best move
  if (
    boardState === "before" &&
    userAttemptUci &&
    userAttemptUci !== moment.best_uci &&
    isMoveLegalOnFen(displayedFen, userAttemptUci)
  ) {
    const parsed = parseUci(userAttemptUci);
    if (parsed) {
      shapes.push({ orig: parsed.from, dest: parsed.to, brush: "yellow" });
    }
  }

  return shapes;
}

/**
 * Render semantic arrows returned by POST /api/games/{id}/what-if, verified
 * against the currently displayed FEN.
 */
export function buildWhatIfArrows(
  response: WhatIfResponse | null,
  boardState: BoardStateRef,
  displayedFen: string,
  visibility: ArrowVisibilityOptions,
): DrawShape[] {
  if (!response) return [];
  const shapes: DrawShape[] = [];
  const seen = new Set<string>();

  if (response.arrows?.length) {
    appendValidatedArrows(
      shapes,
      seen,
      response.arrows,
      boardState,
      displayedFen,
      visibility,
    );
  }

  if (boardState === "after" && visibility.showRed) {
    const hasRed = shapes.some((s) => s.brush === "red");
    const refutationUci = response.dossier?.refutation_lines?.[0]?.first_move_uci;
    if (!hasRed && refutationUci && isMoveLegalOnFen(displayedFen, refutationUci)) {
      const parsed = parseUci(refutationUci);
      if (parsed) {
        const key = `${parsed.from}-${parsed.to}-red`;
        if (!seen.has(key)) {
          seen.add(key);
          shapes.push({ orig: parsed.from, dest: parsed.to, brush: "red" });
        }
      }
    }
  }

  if (boardState === "before" && visibility.showGreen) {
    const hasGreen = shapes.some((s) => s.brush === "green");
    if (
      !hasGreen &&
      response.best_move_uci &&
      isMoveLegalOnFen(displayedFen, response.best_move_uci)
    ) {
      const parsed = parseUci(response.best_move_uci);
      if (parsed) {
        const key = `${parsed.from}-${parsed.to}-green`;
        if (!seen.has(key)) {
          seen.add(key);
          shapes.push({ orig: parsed.from, dest: parsed.to, brush: "green" });
        }
      }
    }
  }

  return shapes;
}

type ActiveRecallGrade =
  | "revealed"
  | "best"
  | "strong"
  | "good"
  | "inaccuracy"
  | "same_as_game"
  | "miss";

export interface ActiveRecallAttempt {
  ply: number;
  revealedOnly: boolean;
  candidateUci: string | null;
  candidateSan: string | null;
  userNote: string;
  grade: ActiveRecallGrade;
  headline: string;
  detail: string;
  winPctLossVsBest: number | null;
}

export function gradeActiveRecallAttempt(
  moment: CriticalMomentRecord,
  candidateUci: string,
  candidateSan: string,
  userNote: string,
): ActiveRecallAttempt {
  const cleanedNote = userNote.trim();
  const candidates = moment.dossier?.candidate_lines ?? [];
  const bestLine = candidates.find((line) => line.first_move_uci === moment.best_uci);
  // Fall back to pre-move eval when candidate_lines omits win_pct for best_uci.
  const bestWinPct = bestLine?.win_pct ?? moment.win_pct_before;
  const matchedLine = candidates.find((line) => line.first_move_uci === candidateUci);

  if (candidateUci === moment.best_uci) {
    return {
      ply: moment.ply,
      revealedOnly: false,
      candidateUci,
      candidateSan,
      userNote: cleanedNote,
      grade: "best",
      headline: "Best Move!",
      detail: `${candidateSan} matches Stockfish 19's #1 choice.`,
      winPctLossVsBest: 0,
    };
  }

  if (matchedLine) {
    const loss = Math.max(0, bestWinPct - matchedLine.win_pct);
    if (loss <= 2.0) {
      return {
        ply: moment.ply,
        revealedOnly: false,
        candidateUci,
        candidateSan,
        userNote: cleanedNote,
        grade: "strong",
        headline: "Strong Alternative",
        detail: `${candidateSan} is ranked #${matchedLine.rank}, only ${loss.toFixed(1)}% Win% behind ${moment.best_san}.`,
        winPctLossVsBest: loss,
      };
    }
    if (loss <= 5.0) {
      return {
        ply: moment.ply,
        revealedOnly: false,
        candidateUci,
        candidateSan,
        userNote: cleanedNote,
        grade: "good",
        headline: "Solid Find",
        detail: `${candidateSan} is ranked #${matchedLine.rank} (${loss.toFixed(1)}% Win% behind ${moment.best_san}).`,
        winPctLossVsBest: loss,
      };
    }
    if (loss <= 10.0) {
      return {
        ply: moment.ply,
        revealedOnly: false,
        candidateUci,
        candidateSan,
        userNote: cleanedNote,
        grade: "inaccuracy",
        headline: "Close, But Inaccurate",
        detail: `${candidateSan} gives back ${loss.toFixed(1)}% Win% vs ${moment.best_san}.`,
        winPctLossVsBest: loss,
      };
    }
    return {
      ply: moment.ply,
      revealedOnly: false,
      candidateUci,
      candidateSan,
      userNote: cleanedNote,
      grade: "miss",
      headline: "Not the Best Choice",
      detail: `${candidateSan} drops ${loss.toFixed(1)}% Win% compared to ${moment.best_san}.`,
      winPctLossVsBest: loss,
    };
  }

  if (candidateUci === moment.played_uci) {
    return {
      ply: moment.ply,
      revealedOnly: false,
      candidateUci,
      candidateSan,
      userNote: cleanedNote,
      grade: "same_as_game",
      headline: "Same Move as the Game",
      detail: `${candidateSan} drops ${moment.win_pct_drop.toFixed(1)}% Win%. Stockfish preferred ${moment.best_san}.`,
      winPctLossVsBest: moment.win_pct_drop,
    };
  }

  const topCount = candidates.length > 0 ? candidates.length : 4;
  return {
    ply: moment.ply,
    revealedOnly: false,
    candidateUci,
    candidateSan,
    userNote: cleanedNote,
    grade: "miss",
    headline: "Missed Stockfish's Top Move",
    detail: `${candidateSan} wasn't in Stockfish's top ${topCount} lines here. Best was ${moment.best_san}.`,
    winPctLossVsBest: null,
  };
}

export function formatFallbackReason(reason: string): string {
  const trimmed = reason.trim();
  if (!trimmed) return "Fell back to verified Stockfish facts.";
  if (trimmed === "spend_cap_reached") {
    return "API spend cap reached — showing verified engine facts instead.";
  }
  if (trimmed === "missing_api_key") {
    return "No Gemini API key configured — showing verified engine facts instead.";
  }
  if (trimmed.startsWith("api_error:")) {
    const detail = trimmed.slice("api_error:".length).trim() || "request error";
    return `AI coach request failed (${detail}) — showing verified engine facts instead.`;
  }
  if (trimmed.startsWith("verification_failed:")) {
    const detail = trimmed.slice("verification_failed:".length).trim();
    return detail
      ? `Draft did not pass Stockfish safety check (${detail}).`
      : "Draft did not pass Stockfish safety check.";
  }
  return trimmed;
}
