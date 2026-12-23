/** Pure sparring display helpers: Elo clamping, move-source badges, move pairing, and take-back/optimistic board resolution. */
import { Chess } from "chess.js";
import type { Square as Key } from "chess.js";
import type { SavedMatch, Side, SparringMoveSource, Spot64Hint } from "../types/api";
import { computeLegalDests, parseUci } from "../utils/chessHelpers";
import type { DrawShape } from "../utils/boardInput";
import { BookOpen, Bot, Cpu } from "lucide-react";

export interface PendingBlunder {
  fenBefore: string;
  fenAfterUser: string;
  userMoveUci: string;
  hint: Spot64Hint;
}

export interface MovePreview {
  fen: string;
  lastMove: [Key, Key];
}

export function clampElo(value: number): number {
  if (!Number.isFinite(value)) return 1500;
  return Math.max(600, Math.min(2400, Math.round(value / 100) * 100));
}

export function sourceBadge(source: SparringMoveSource | null): {
  label: string;
  classes: string;
  Icon: typeof Bot;
} | null {
  if (!source) return null;
  if (source === "opening_book_weakness") {
    return {
      label: "Weakness Book",
      classes:
        "border-amber-400 bg-amber-100 text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-300",
      Icon: BookOpen,
    };
  }
  if (source === "maia3") {
    return {
      label: "Maia-3 · Local",
      classes:
        "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/15 dark:text-sky-300",
      Icon: Bot,
    };
  }
  if (source === "stockfish_local") {
    return {
      label: "Stockfish · Local",
      classes:
        "border-emerald-400 bg-emerald-100 text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300",
      Icon: Cpu,
    };
  }
  return {
    label: "Stockfish",
    classes:
      "border-violet-400 bg-violet-100 text-violet-900 dark:border-violet-500/40 dark:bg-violet-500/15 dark:text-violet-300",
    Icon: Cpu,
  };
}

export function formatMovePairs(movesSan: string[]): { moveNumber: number; white: string; black?: string }[] {
  const pairs: { moveNumber: number; white: string; black?: string }[] = [];
  for (let i = 0; i < movesSan.length; i += 2) {
    pairs.push({
      moveNumber: Math.floor(i / 2) + 1,
      white: movesSan[i],
      black: movesSan[i + 1],
    });
  }
  return pairs;
}

export function displayedPosition(
  snapshot: SavedMatch["position"], userColor: Side, pendingBlunder: PendingBlunder | null,
  previewBestMove: boolean, optimisticPosition: MovePreview | null, busy: boolean,
) {
  const last = parseUci(snapshot.moves_uci.at(-1) ?? null);
  let fenToRender = snapshot.fen;
  let lastMove: [Key, Key] | undefined = last ? [last.from, last.to] : undefined;
  const autoShapes: DrawShape[] = [];

  if (pendingBlunder) {
    if (previewBestMove) {
      fenToRender = pendingBlunder.fenBefore;
      lastMove = undefined;
      const bestParsed = parseUci(pendingBlunder.hint.best_move_uci);
      if (bestParsed) {
        autoShapes.push({
          orig: bestParsed.from,
          dest: bestParsed.to,
          brush: "green",
        });
      }
    } else {
      fenToRender = pendingBlunder.fenAfterUser;
      const userParsed = parseUci(pendingBlunder.userMoveUci);
      lastMove = userParsed ? [userParsed.from, userParsed.to] : undefined;
      for (const arrow of pendingBlunder.hint.arrows) {
        if (arrow.board_state === "after" && arrow.color === "red") {
          autoShapes.push({
            orig: arrow.from_sq as Key,
            dest: arrow.to_sq as Key,
            brush: "red",
          });
        }
      }
    }
  } else if (optimisticPosition) {
    fenToRender = optimisticPosition.fen;
    lastMove = optimisticPosition.lastMove;
  }

  const chess = new Chess(fenToRender);
  const turnColor: Side = chess.turn() === "w" ? "white" : "black";
  const canUserMove =
    !busy &&
    !pendingBlunder &&
    !snapshot.game_over &&
    turnColor === userColor;

  return {
    fen: chess.fen(),
    turnColor,
    check: chess.isCheck(),
    lastMove,
    legalDests: canUserMove ? computeLegalDests(chess) : new Map<Key, Key[]>(),
    autoShapes,
    canUserMove,
  };
}
