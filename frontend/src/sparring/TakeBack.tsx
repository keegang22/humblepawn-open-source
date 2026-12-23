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
      className="shrink-0 rounded-xl border border-rose-500 bg-threat p-3.5 text-threat-ink shadow-sm"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 items-start gap-2">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <div>
            <div className="text-sm font-bold">
              Take-Back Coach · Pause and retry
            </div>
            <div className="text-xs tabular-nums">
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
          className="inline-flex min-h-10 flex-1 items-center justify-center gap-1.5 whitespace-nowrap rounded-lg bg-undo px-3 text-xs font-bold text-undo-ink transition hover:brightness-95 disabled:opacity-60"
        >
          <Undo2 className="h-3.5 w-3.5" />
          Undo / Retry
        </button>
        <button
          type="button"
          onClick={() => setPreviewBestMove((v) => !v)}
          disabled={game.blocked}
          aria-pressed={previewBestMove}
          className="inline-flex min-h-10 items-center justify-center gap-1 rounded-lg border border-line-strong bg-surface px-2.5 text-xs font-semibold text-ink transition hover:bg-interactive disabled:opacity-60"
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
          className="inline-flex min-h-10 items-center justify-center rounded-lg border border-line-strong bg-surface px-2.5 text-xs font-semibold text-ink transition hover:bg-interactive disabled:opacity-60"
        >
          Play Anyway
        </button>
      </div>
    </section>
  );
}
