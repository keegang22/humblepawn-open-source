/** Analysis sidebar toggles and live output for optional in-browser Stockfish 19 and Maia-3 (paused during Active Recall). */
import { AlertTriangle, Bot, Cpu, Loader2, ShieldCheck } from "lucide-react";
import {
  formatEngineScore,
  formatPvToSan,
  getMaia3TierLabel,
  getSideToMoveFromFen,
  getStockfishTierLabel,
  type HeavyTierWarning,
  type Maia3SessionState,
  type StockfishSessionState,
} from "../engines/browserEngineController";
import type { Maia3TierId, StockfishTierId } from "../engines/manifest";

interface LocalEnginePanelProps {
  fen: string;
  userElo: number;
  isRecallLocked: boolean;
  stockfishEnabled: boolean;
  onToggleStockfish: () => void;
  stockfishState: StockfishSessionState;
  stockfishTierId: StockfishTierId;
  stockfishWarning: HeavyTierWarning | null;
  maiaEnabled: boolean;
  onToggleMaia: () => void;
  maiaState: Maia3SessionState;
  maiaTierId: Maia3TierId;
  maiaWarning: HeavyTierWarning | null;
  maiaCalibrationStatus?: "idle" | "loading" | "calibrating" | "ready" | "error";
  maiaCalibrationProgress?: { completed: number; total: number } | null;
  maiaCalibrationError?: string | null;
  onAllowHeavyDownloads: () => void;
  onOpenSettings: () => void;
}

export function LocalEnginePanel({
  fen,
  userElo,
  isRecallLocked,
  stockfishEnabled,
  onToggleStockfish,
  stockfishState,
  stockfishTierId,
  stockfishWarning,
  maiaEnabled,
  onToggleMaia,
  maiaState,
  maiaTierId,
  maiaWarning,
  maiaCalibrationStatus = "idle",
  maiaCalibrationProgress = null,
  maiaCalibrationError = null,
  onAllowHeavyDownloads,
  onOpenSettings,
}: LocalEnginePanelProps) {
  const sideToMove = getSideToMoveFromFen(fen);
  const sfLabel = getStockfishTierLabel(stockfishState.tierId ?? stockfishTierId);
  const maiaLabel = getMaia3TierLabel(maiaState.tierId ?? maiaTierId);
  const topLine = stockfishState.lines[0] ?? null;

  return (
    <section
      aria-label="Browser engines"
      data-testid="local-engine-panel"
      className="shrink-0 space-y-2 border-t border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-2.5 text-xs"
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

          <button
            type="button"
            aria-pressed={maiaEnabled}
            data-testid="toggle-browser-maia3"
            onClick={onToggleMaia}
            className={`inline-flex min-h-7 items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-semibold transition focus-visible:ring-2 focus-visible:ring-sky-700 dark:focus-visible:ring-sky-400 ${
              maiaEnabled
                ? "border-emerald-400 bg-emerald-100 text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/20 dark:text-emerald-300"
                : "border-[var(--border-subtle)] bg-[var(--bg-panel)] text-slate-700 hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-300 dark:hover:text-slate-100"
            }`}
          >
            <Bot className="h-3.5 w-3.5 shrink-0" />
            <span>{maiaLabel}</span>
            <span className="rounded px-1 text-[9px] font-bold uppercase opacity-85">
              {maiaEnabled ? "ON" : "OFF"}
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

      {isRecallLocked && (stockfishEnabled || maiaEnabled) && (
        <p className="text-[11px] text-slate-600 dark:text-slate-400">
          Browser engine output paused while Active Recall is locked.
        </p>
      )}

      {/* Heavy Download / Storage Quota Warning */}
      {!isRecallLocked &&
        ((stockfishEnabled && stockfishWarning) || (maiaEnabled && maiaWarning)) && (
          <div className="space-y-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300">
            <div className="flex items-start gap-1.5">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <div className="space-y-1">
                {stockfishEnabled && stockfishWarning && <p>{stockfishWarning.message}</p>}
                {maiaEnabled && maiaWarning && <p>{maiaWarning.message}</p>}
              </div>
            </div>
            {((stockfishEnabled && stockfishWarning?.requiresOptIn) ||
              (maiaEnabled && maiaWarning?.requiresOptIn)) && (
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

      {/* Live Browser Maia-3 Predictions */}
      {!isRecallLocked && maiaEnabled && !maiaWarning?.requiresOptIn && (
        <div className="space-y-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-2">
          <div className="flex items-center justify-between gap-2 text-[11px]">
            <span className="inline-flex items-center gap-1.5 font-semibold text-slate-900 dark:text-slate-100">
              {maiaState.status === "loading" || maiaState.status === "predicting" ? (
                <Loader2 className="h-3 w-3 animate-spin text-emerald-700 dark:text-emerald-400" />
              ) : (
                <Bot className="h-3 w-3 text-emerald-700 dark:text-emerald-400" />
              )}
              <span>
                {maiaLabel} · calibrated to your Elo {userElo}
              </span>
              {maiaState.provider && (
                <span className="rounded bg-emerald-100 px-1 py-0.25 text-[9px] font-semibold uppercase text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
                  {maiaState.provider}
                </span>
              )}
            </span>
            {maiaState.result && (
              <span className="tabular-nums text-[10px] text-slate-600 dark:text-slate-400">
                W {Math.round(maiaState.result.wdlPermille[0] / 10)}% · D{" "}
                {Math.round(maiaState.result.wdlPermille[1] / 10)}% · L{" "}
                {Math.round(maiaState.result.wdlPermille[2] / 10)}%
              </span>
            )}
          </div>

          {maiaState.error && (
            <p className="rounded border border-rose-400 bg-rose-100 px-2 py-1 text-[11px] text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
              {maiaState.error}
            </p>
          )}
          {maiaCalibrationStatus === "calibrating" && maiaCalibrationProgress && (
            <div className="flex items-center gap-1.5 text-[10px] tabular-nums text-emerald-800 dark:text-emerald-300">
              <Loader2 className="h-3 w-3 animate-spin" />
              <span>
                Calibrating key moments on this device: {maiaCalibrationProgress.completed} /{" "}
                {maiaCalibrationProgress.total}
              </span>
            </div>
          )}
          {maiaCalibrationError && maiaCalibrationError !== maiaState.error && (
            <p className="rounded border border-rose-400 bg-rose-100 px-2 py-1 text-[11px] text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
              {maiaCalibrationError}
            </p>
          )}

          {maiaState.result && maiaState.result.topMoves.length > 0 && (
            <ul className="space-y-1">
              {maiaState.result.topMoves.slice(0, 5).map((mv) => {
                const san = formatPvToSan(fen, [mv.uci], 1)[0] ?? mv.uci;
                const pct = Math.round(mv.probability * 100);
                return (
                  <li key={mv.uci} className="flex items-center gap-2 text-[11px]">
                    <span className="w-12 shrink-0 font-mono font-semibold text-slate-900 dark:text-slate-100">
                      {san}
                    </span>
                    <div className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-700/70">
                      <div
                        className="h-full rounded-full bg-emerald-700 dark:bg-emerald-400"
                        style={{ width: `${Math.max(2, Math.min(100, pct))}%` }}
                      />
                    </div>
                    <span className="w-9 shrink-0 text-right font-mono tabular-nums text-slate-600 dark:text-slate-400">
                      {pct}%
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
