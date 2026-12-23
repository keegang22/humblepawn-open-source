import type { Move } from "chess.js";

export interface ScratchpadPly {
  ply: number;
  san: string;
  uci: string;
  fenBefore: string;
  fenAfter: string;
}

export function recordScratchpadPly(move: Move, ply: number): ScratchpadPly {
  return {
    ply,
    san: move.san,
    uci: `${move.from}${move.to}${move.promotion ?? ""}`,
    fenBefore: move.before,
    fenAfter: move.after,
  };
}

export function continueExploration<Step extends { position: { fen: string } }>(
  steps: Step[],
  index: number,
  base: Step,
  next: Step,
): { steps: Step[]; index: number } {
  if (steps[index]?.position.fen !== base.position.fen) {
    return { steps: [base, next], index: 1 };
  }
  const nextIndex = index + 1;
  if (steps[nextIndex]?.position.fen === next.position.fen) {
    return { steps, index: nextIndex };
  }
  return { steps: [...steps.slice(0, nextIndex), next], index: nextIndex };
}
