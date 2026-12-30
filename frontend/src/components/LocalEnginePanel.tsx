/** Analysis sidebar toggle and live output for optional in-browser Stockfish 19 (paused during Active Recall). */
import { AlertTriangle, Cpu, Loader2, ShieldCheck } from "lucide-react";
import {
  formatEngineScore,
  formatPvToSan,
  getSideToMoveFromFen,
  getStockfishTierLabel,
  type HeavyTierWarning,
  type StockfishSessionState,
} from "../engines/browserEngineController";
import type { StockfishTierId } from "../engines/manifest";

interface LocalEnginePanelProps {
  fen: string;
  isRecallLocked: boolean;
  stockfishEnabled: boolean;
  onToggleStockfish: () => void;
  stockfishState: StockfishSessionState;
  stockfishTierId: StockfishTierId;
  stockfishWarning: HeavyTierWarning | null;
  onAllowHeavyDownloads: () => void;
  onOpenSettings: () => void;
}

export function LocalEnginePanel({
  fen,
  isRecallLocked,
  stockfishEnabled,
  onToggleStockfish,
  stockfishState,
  stockfishTierId,
  stockfishWarning,
  onAllowHeavyDownloads,
  onOpenSettings,
}: LocalEnginePanelProps) {
  const sideToMove = getSideToMoveFromFen(fen);
  const sfLabel = getStockfishTierLabel(stockfishState.tierId ?? stockfishTierId);
  const topLine = stockfishState.lines[0] ?? null;

  return (
    <section
      aria-label="Browser engines"
      data-testid="local-engine-panel"
      className="shrink-0 space-y-3 bg-surface p-3 text-xs sm:p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            aria-pressed={stockfishEnabled}
            data-testid="toggle-browser-stockfish"
            onClick={onToggleStockfish}
            className={`inline-flex min-h-7 items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-semibold transition focus-visible:ring-2 focus-visible:ring-sky-700 dark:focus-visible:ring-sky-400 ${
              stockfishEnabled
                ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300"
                : "border-[var(--border-subtle)] bg-[var(--bg-panel)] text-slate-700 hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-300 dark:hover:text-slate-100"
            }`}
          >
            <Cpu className="h-3.5 w-3.5 shrink-0" />
            <span>{sfLabel}</span>
            <span className="rounded px-1 text-[9px] font-bold uppercase opacity-85">
              {stockfishEnabled ? "ON" : "OFF"}
            </span>
          </button>
        </div>

        <button
          type="button"
          onClick={onOpenSettings}
          className="min-h-6 text-[10px] font-medium text-slate-600 underline hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200"
        >
          Engine Tier
        </button>
      </div>

      {isRecallLocked && stockfishEnabled && (
        <p className="text-[11px] text-slate-600 dark:text-slate-400">
          Browser engine output paused while Active Recall is locked.
        </p>
      )}

      {/* Heavy Download / Storage Quota Warning */}
      {!isRecallLocked &&
        stockfishEnabled && stockfishWarning && (
          <div className="space-y-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300">
            <div className="flex items-start gap-1.5">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <p>{stockfishWarning.message}</p>
            </div>
            {stockfishWarning.requiresOptIn && (
              <div className="flex flex-wrap items-center gap-2 pt-0.5">
                <button
                  type="button"
                  onClick={onAllowHeavyDownloads}
                  className="inline-flex min-h-7 items-center rounded-md bg-blue-700 px-2.5 py-1 text-[11px] font-semibold text-white transition hover:bg-blue-800 dark:bg-blue-600 dark:hover:bg-blue-500"
                >
                  Allow &gt;25 MB Downloads
                </button>
                <button
                  type="button"
                  onClick={onOpenSettings}
                  className="text-[11px] font-medium underline"
                >
                  Open Settings
                </button>
              </div>
            )}
          </div>
        )}

      {/* Live Browser Stockfish Output */}
      {!isRecallLocked && stockfishEnabled && !stockfishWarning?.requiresOptIn && (
        <div className="space-y-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-2">
          <div className="flex items-center justify-between gap-2 text-[11px]">
            <span className="inline-flex items-center gap-1.5 font-semibold text-slate-900 dark:text-slate-100">
              {stockfishState.status === "loading" || stockfishState.status === "analyzing" ? (
                <Loader2 className="h-3 w-3 animate-spin text-sky-700 dark:text-sky-400" />
              ) : (
                <ShieldCheck className="h-3 w-3 text-emerald-700 dark:text-emerald-400" />
              )}
              <span>{sfLabel}</span>
              {stockfishState.tierId === "stockfish-19" && (
                <span className="rounded bg-sky-100 px-1 py-0.25 text-[9px] font-semibold text-sky-900 dark:bg-sky-500/20 dark:text-sky-300">
                  MT
                </span>
              )}
            </span>
            <span className="font-mono text-[11px] font-bold tabular-nums text-slate-900 dark:text-slate-100">
              {stockfishState.status === "loading"
                ? "Loading…"
                : topLine
                  ? `${formatEngineScore(topLine.cp, topLine.mate, sideToMove)} · d${topLine.depth}`
                  : stockfishState.status === "analyzing"
                    ? "Thinking…"
                    : "—"}
            </span>
          </div>

          {stockfishState.error && (
            <p className="rounded border border-rose-400 bg-rose-100 px-2 py-1 text-[11px] text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
              {stockfishState.error}
            </p>
          )}

          {stockfishState.lines.length > 0 && (
            <ul className="space-y-1 text-[11px]">
              {stockfishState.lines.slice(0, 3).map((line) => {
                const sanMoves = formatPvToSan(fen, line.pv, 6);
                return (
                  <li
                    key={line.multipv}
                    className="flex items-baseline gap-2 rounded bg-[var(--bg-elevated)] px-2 py-1"
                  >
                    <span className="w-11 shrink-0 font-mono font-bold tabular-nums text-sky-900 dark:text-sky-300">
                      {formatEngineScore(line.cp, line.mate, sideToMove)}
                    </span>
                    <span className="min-w-0 truncate font-mono text-slate-700 dark:text-slate-300">
                      {sanMoves.length > 0 ? sanMoves.join(" ") : line.pv.slice(0, 5).join(" ")}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}
