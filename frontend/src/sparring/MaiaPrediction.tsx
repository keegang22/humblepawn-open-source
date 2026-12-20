/** Opt-in on-device Maia-3 move prediction card scoped to live Play AI positions (disabled while paused or finished). */
import { useMemo, useState } from "react";
import {
  buildHistoryFensFromMoves,
  formatPvToSan,
  getMaia3TierLabel,
} from "../engines/browserEngineController";
import { useBrowserMaia3, useEnginePreferences } from "../engines/useBrowserEngines";
import { AlertTriangle, Bot, Loader2 } from "lucide-react";
import type { CoachRegistryEntry } from "../types/api";
import type { Match } from "./useMatch";

interface PredictionProps {
  visible: boolean;
  game: Match;
  coach: CoachRegistryEntry;
  botElo: number;
  defaultElo: number;
}

export function MaiaPrediction({ visible, game, coach, botElo, defaultElo }: PredictionProps) {
  const [localMaiaEnabled, setLocalMaiaEnabled] = useState(false);
  const snapshot = game.position;
  const enabled = visible && !game.blocked && !game.pendingBlunder && !snapshot.game_over;

  const {
    prefs: enginePrefs,
    quota: engineQuota,
    updatePrefs: updateEnginePrefs,
  } = useEnginePreferences();

  const maiaHistoryFens = useMemo(
    () => buildHistoryFensFromMoves(snapshot.moves_uci, snapshot.fen, 8),
    [snapshot.fen, snapshot.moves_uci],
  );

  const browserMaia3 = useBrowserMaia3({
    enabled: enabled && localMaiaEnabled,
    fen: snapshot.fen,
    historyFens: maiaHistoryFens,
    selfElo: botElo,
    oppoElo: defaultElo,
    prefs: enginePrefs,
    quota: engineQuota,
    multipv: 5,
    temperature: coach.engine_config.temperature,
    topP: coach.engine_config.top_p,
  });
  const activeMaiaLabel = getMaia3TierLabel(
    browserMaia3.state.tierId ?? browserMaia3.tierId,
  );
  return (
    <section
      aria-label="Browser Maia-3 prediction"
      className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3 text-xs"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5">
          <Bot className="h-3.5 w-3.5 shrink-0 text-emerald-800 dark:text-emerald-400" />
          <span className="truncate font-semibold text-slate-900 dark:text-slate-100">
            {activeMaiaLabel} (Browser)
          </span>
          {browserMaia3.state.provider && (
            <span className="rounded bg-emerald-100 px-1 py-0.25 text-[9px] font-semibold uppercase text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
              {browserMaia3.state.provider}
            </span>
          )}
        </div>
        <button
          type="button"
          aria-pressed={localMaiaEnabled}
          aria-label="Predict human moves with browser Maia-3"
          data-testid="toggle-play-ai-maia3"
          onClick={() => setLocalMaiaEnabled((v) => !v)}
          className={`inline-flex min-h-7 shrink-0 items-center rounded-md border px-2 py-0.5 text-[10px] font-bold uppercase transition ${
            localMaiaEnabled
              ? "border-emerald-400 bg-emerald-100 text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/20 dark:text-emerald-300"
              : "border-[var(--border-subtle)] bg-[var(--bg-panel)] text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
          }`}
        >
          {localMaiaEnabled ? "ON" : "OFF"}
        </button>
      </div>

      <p className="leading-relaxed text-[var(--text-secondary)]">
        Predict human moves on this device. The first use downloads the selected model.
      </p>
      {localMaiaEnabled && browserMaia3.warning && (
        <div className="space-y-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300">
          <div className="flex items-start gap-1.5">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>{browserMaia3.warning.message}</span>
          </div>
          {browserMaia3.warning.requiresOptIn && (
            <button
              type="button"
              onClick={() => updateEnginePrefs({ allowHeavyDownloads: true })}
              className="inline-flex min-h-7 items-center rounded-md bg-blue-700 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-blue-800 dark:bg-blue-600 dark:hover:bg-blue-500"
            >
              Allow &gt;25 MB Downloads
            </button>
          )}
        </div>
      )}

      {localMaiaEnabled && browserMaia3.state.error && (
        <div className="rounded-lg border border-rose-400 bg-rose-100 px-2.5 py-1.5 text-[11px] text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
          {browserMaia3.state.error}
        </div>
      )}

      {localMaiaEnabled &&
        !browserMaia3.warning?.requiresOptIn &&
        (browserMaia3.state.status === "loading" ||
          browserMaia3.state.status === "predicting") && (
          <div className="flex items-center gap-1.5 text-[11px] text-slate-600 dark:text-slate-400">
            <Loader2 className="h-3 w-3 animate-spin" />
            <span>
              {browserMaia3.state.status === "loading"
                ? "Loading Maia-3 ONNX model…"
                : `Predicting Elo ${botElo} moves…`}
            </span>
          </div>
        )}

      {enabled && browserMaia3.state.result && (
        <div className="space-y-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-2">
          <div className="flex items-center justify-between text-[10px] text-slate-600 tabular-nums dark:text-slate-400">
            <span>Human candidates ({botElo} Elo)</span>
            <span>
              W {Math.round(browserMaia3.state.result.wdlPermille[0] / 10)}% · D{" "}
              {Math.round(browserMaia3.state.result.wdlPermille[1] / 10)}% · L{" "}
              {Math.round(browserMaia3.state.result.wdlPermille[2] / 10)}%
            </span>
          </div>
          <ul className="space-y-1">
            {browserMaia3.state.result.topMoves.slice(0, 5).map((mv) => {
              const san = formatPvToSan(snapshot.fen, [mv.uci], 1)[0] ?? mv.uci;
              const pct = Math.round(mv.probability * 100);
              return (
                <li key={mv.uci} className="flex items-center gap-2 text-[11px]">
                  <span className="w-12 shrink-0 font-mono font-semibold text-slate-900 dark:text-slate-100">
                    {san}
                  </span>
                  <div className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-700/70">
                    <div
                      className="h-full rounded-full bg-emerald-700 dark:bg-emerald-400"
                      style={{ width: `${Math.min(100, pct)}%` }}
                    />
                  </div>
                  <span className="w-8 shrink-0 text-right font-mono tabular-nums text-slate-600 dark:text-slate-400">
                    {pct}%
                  </span>
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </section>
  );
}
