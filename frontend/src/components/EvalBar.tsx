/** Vertical White Win% evaluation bar respecting board orientation, Active Recall hiding, and local-vs-game source tooltips. */
import { EyeOff } from "lucide-react";
import type { Side } from "../types/api";

interface EvalBarProps {
  winPctWhite: number | null;
  orientation: Side;
  hidden?: boolean;
  source?: "game" | "local";
}

export function EvalBar({
  winPctWhite,
  orientation,
  hidden = false,
  source = "game",
}: EvalBarProps) {
  if (hidden) {
    return (
      <div
        className="relative flex w-8 shrink-0 flex-col items-center justify-center overflow-hidden rounded-md border border-indigo-500/40 bg-slate-900 shadow-inner select-none"
        title="Evaluation hidden during Active Recall"
        aria-label="Evaluation bar hidden during Active Recall"
      >
        <EyeOff className="h-3.5 w-3.5 text-indigo-400" />
        <span className="mt-1 text-[9px] font-bold uppercase tracking-widest text-indigo-300/80 [writing-mode:vertical-rl]">
          Hidden
        </span>
      </div>
    );
  }

  if (winPctWhite === null || Number.isNaN(winPctWhite)) {
    return (
      <div
        className="relative flex w-8 shrink-0 flex-col items-center justify-center overflow-hidden rounded-md border border-[var(--border-subtle)] bg-slate-800/85 shadow-inner select-none"
        title="Evaluation unavailable for this branch or unanalyzed position"
        aria-label="Evaluation bar unavailable"
      >
        <div className="pointer-events-none absolute inset-x-0 top-1/2 z-10 h-px border-t border-dashed border-slate-500/60" />
        <span className="relative z-20 rounded bg-slate-900/80 px-1 py-0.5 text-[10px] font-bold leading-none text-slate-300">
          —
        </span>
      </div>
    );
  }

  const clampedWhite = Math.max(0, Math.min(100, winPctWhite));
  const displayWhite = `${Math.round(clampedWhite)}%`;
  const whiteAdvantaged = clampedWhite >= 50;

  // When White is at bottom, White's bar grows upward from bottom.
  // When Black is at bottom (flipped), White's bar grows downward from top.
  const whiteAtBottom = orientation === "white";

  return (
    <div
      className="relative flex w-8 shrink-0 flex-col overflow-hidden rounded-md border border-[var(--border-strong)] bg-slate-900 shadow-inner select-none"
      title={
        source === "local"
          ? `White Win%: ${clampedWhite.toFixed(1)}% (Local Browser Stockfish 19)`
          : `White Win%: ${clampedWhite.toFixed(1)}%`
      }
      aria-label={
        source === "local"
          ? `White win probability ${clampedWhite.toFixed(1)} percent from local browser Stockfish`
          : `White win probability ${clampedWhite.toFixed(1)} percent`
      }
    >
      {/* White portion */}
      <div
        className={`absolute inset-x-0 bg-slate-100 transition-all duration-300 ease-out ${
          whiteAtBottom ? "bottom-0" : "top-0"
        }`}
        style={{ height: `${clampedWhite}%` }}
      />

      {/* Midpoint 50% marker */}
      <div className="pointer-events-none absolute inset-x-0 top-1/2 z-10 h-px bg-sky-500/70" />

      {/* Percentage label positioned on the dominant side */}
      <div
        className={`pointer-events-none absolute inset-x-0 z-20 flex justify-center px-0.5 text-[10px] font-bold tabular-nums leading-none ${
          whiteAtBottom
            ? whiteAdvantaged
              ? "bottom-1.5 text-slate-900"
              : "top-1.5 text-slate-100"
            : whiteAdvantaged
              ? "top-1.5 text-slate-900"
              : "bottom-1.5 text-slate-100"
        }`}
      >
        {displayWhite}
      </div>
    </div>
  );
}
