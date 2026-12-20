/** Live Take-Back Coach pause card rendering Spot64 hints with Undo, Best-Move preview, and Play Anyway controls. */
import { Sparkles, AlertTriangle, Eye, EyeOff, Undo2 } from "lucide-react";
import type { Match } from "./useMatch";

export function TakeBack({ game }: { game: Match }) {
  const { pendingBlunder, previewBestMove, setPreviewBestMove } = game;
  if (!pendingBlunder) return null;
  return (
    <section
      aria-label="Live Take-Back Coach"
      data-testid="take-back-card"
      className="rounded-xl border border-rose-400 bg-rose-100 p-3.5 shadow-sm dark:border-rose-500/50 dark:bg-rose-500/10"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-2 text-rose-900 dark:text-rose-300">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <div>
            <div className="text-xs font-bold">
              Take-Back Coach · Pause and retry
            </div>
            <div className="text-[11px] text-rose-800 tabular-nums dark:text-rose-200/90">
              {pendingBlunder.hint.played_san} drops{" "}
              <strong>{pendingBlunder.hint.win_pct_drop.toFixed(1)} points</strong> in win chance (
              {pendingBlunder.hint.win_pct_before.toFixed(1)}% →{" "}
              {pendingBlunder.hint.win_pct_after.toFixed(1)}%)
            </div>
          </div>
        </div>
        <span
          className="shrink-0 rounded-full border border-rose-400 bg-[var(--bg-panel)] px-2 py-0.5 text-[10px] font-semibold text-rose-900 dark:border-rose-400/35 dark:text-rose-200"
          title={
            pendingBlunder.hint.fallback_reason
              ? `Fallback reason: ${pendingBlunder.hint.fallback_reason}`
              : `Selected by ${pendingBlunder.hint.model_name}`
          }
        >
          {pendingBlunder.hint.selection_source === "gemini"
            ? "Spot64 · Gemini"
            : "Local hints"}
        </span>
      </div>
      <ul className="mt-3 space-y-2">
        {pendingBlunder.hint.selected_frames.map((frame) => (
          <li
            key={frame.frame_id}
            className="rounded-lg border border-rose-300 bg-[var(--bg-panel)] px-2.5 py-2 text-xs leading-relaxed text-[var(--text-primary)] dark:border-rose-500/25"
          >
            {frame.text}
          </li>
        ))}
      </ul>

      {previewBestMove && (
        <div className="mt-2.5 rounded-lg border border-emerald-400 bg-emerald-100 px-2.5 py-1.5 text-xs font-medium text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300">
          <Sparkles className="mr-1 inline h-3.5 w-3.5" />
          Best move before {pendingBlunder.hint.played_san}:{" "}
          <strong>{pendingBlunder.hint.best_move_san}</strong>
        </div>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={game.undo}
            disabled={!game.canUndo}
          className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-amber-800 px-3 py-1.5 text-xs font-bold text-white transition hover:bg-amber-900 dark:bg-amber-400 dark:text-slate-950 dark:hover:bg-amber-300"
        >
          <Undo2 className="h-3.5 w-3.5" />
          Undo / Retry
        </button>
        <button
          type="button"
          onClick={() => setPreviewBestMove((v) => !v)}
            disabled={game.blocked}
            aria-pressed={previewBestMove}
          className="inline-flex items-center justify-center gap-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-secondary)] transition hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
        >
          {previewBestMove ? (
            <>
              <EyeOff className="h-3.5 w-3.5" />
              Hide Best
            </>
          ) : (
            <>
              <Eye className="h-3.5 w-3.5" />
              Show Best
            </>
          )}
        </button>
        <button
          type="button"
          onClick={game.continueAnyway}
          disabled={game.blocked}
          className="inline-flex items-center justify-center rounded-lg border border-[var(--border-subtle)] bg-transparent px-2.5 py-1.5 text-[11px] font-medium text-[var(--text-secondary)] transition hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:opacity-50"
        >
          Play Anyway
        </button>
      </div>
    </section>
  );
}
