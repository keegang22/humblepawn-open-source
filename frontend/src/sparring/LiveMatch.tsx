/** Active Play AI match view combining the board, take-back pause card, browser Maia-3 preview, and move history. */
import { useEffect, useMemo, useRef, useState } from "react";
import { DEFAULT_POSITION } from "chess.js";
import { AlertTriangle, ArrowLeft, ArrowLeftRight, Bot, ChevronDown, Cpu, Loader2, Microscope, Undo2 } from "lucide-react";
import { ChessBoardView } from "../components/ChessBoardView";
import { EngineDownloadBanner } from "../components/EngineDownloadBanner";
import { MoveNavigation } from "../components/MoveNavigation";
import { ANALYZE_ACTION_LABEL, PLAY_AI_NAV_LABEL } from "../config/brand";
import {
  evaluateHeavyTierWarning,
  getMaia3TierLabel,
  getStockfishTierLabel,
} from "../engines/browserEngineController";
import type { CoachRegistryEntry, Side } from "../types/api";
import { buildVariationPositions } from "../utils/chessHelpers";
import { MaiaPrediction } from "./MaiaPrediction";
import { MatchOptions } from "./MatchOptions";
import { TakeBack } from "./TakeBack";
import { formatMovePairs, sourceBadge } from "./position";
import { useMatch, type MatchProps } from "./useMatch";

interface Props extends MatchProps {
  visible: boolean;
  coach: CoachRegistryEntry;
  defaultElo: number;
}

const control = "inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2.5 text-xs font-semibold hover:bg-[var(--bg-hover)] disabled:opacity-50";

export function LiveMatch(props: Props) {
  const { coach, visible, defaultElo, match, openMenu } = props;
  const game = useMatch(props);
  const {
    position, board, orientation, setOrientation, feedback, busy, action, error, userColor, pendingBlunder,
  } = game;
  const [historyPly, setHistoryPly] = useState<number | null>(null);
  const { positions } = useMemo(
    () => buildVariationPositions(DEFAULT_POSITION, 0, position.moves_uci),
    [position.moves_uci],
  );
  const maxPly = position.moves_uci.length;
  const ply = historyPly === null ? maxPly : Math.min(historyPly, maxPly);
  const historical = ply < maxPly ? positions[ply] : undefined;
  const displayedBoard = historical ? {
    fen: historical.fen,
    lastMove: historical.lastMove,
    turnColor: historical.turn,
    check: historical.check,
    legalDests: new Map(),
    autoShapes: [],
  } : board;
  const botElo = match.settings.bot_elo ?? coach.engine_config.default_elo;
  const activeEngineTier =
    game.engineChoice === "maia3" ? game.resolvedMaia3TierId : game.resolvedStockfishTierId;
  const engineWarning = evaluateHeavyTierWarning(
    activeEngineTier,
    game.enginePrefs.allowHeavyDownloads,
    game.engineQuota,
  );
  const badge = sourceBadge(position.bot_move_source);
  const movePairs = formatMovePairs(position.moves_san);
  const historyRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const list = historyRef.current;
    if (visible && list) list.scrollTop = list.scrollHeight;
  }, [visible, position.moves_uci.length]);

  function player(color: Side) {
    const mine = color === userColor;
    return (
      <div className="flex min-w-0 flex-wrap items-center gap-2 text-xs font-semibold">
        <span aria-label={color} role="img" className={`h-3.5 w-3.5 rounded-xs border border-slate-500 ${color === "white" ? "bg-slate-100" : "bg-slate-900"}`} />
        <span>{mine ? "You" : `${coach.name} · ${botElo}`}</span>
        {!mine && !historical && badge && (
          <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${badge.classes}`}>
            <badge.Icon className="h-3 w-3" />{badge.label}
          </span>
        )}
      </div>
    );
  }

  return (
    <section aria-label="Live match" className="mx-auto flex min-h-0 w-full max-w-7xl min-w-0 flex-1 flex-col overflow-y-auto lg:flex-row lg:overflow-hidden">
      <div className="flex min-w-0 shrink-0 flex-col items-center p-3 sm:p-4 lg:min-h-0 lg:flex-1 lg:overflow-y-auto">
        <div className="my-auto flex w-full max-w-[min(660px,max(544px,calc(100dvh-190px)))] shrink-0 flex-col gap-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <button type="button" className={control} onClick={openMenu} disabled={busy}>
              <ArrowLeft className="h-4 w-4" /> {PLAY_AI_NAV_LABEL} menu
            </button>
            <span className="max-w-56 truncate text-xs font-medium text-[var(--text-secondary)]" title={position.opening_name ?? undefined}>
              {position.opening_eco && position.opening_eco + " · "}{position.opening_name}
            </span>
          </div>
          <EngineDownloadBanner />
          {player(orientation === "white" ? "black" : "white")}
          <div className="aspect-square w-full">
            <ChessBoardView {...displayedBoard} orientation={orientation} onUserMove={historical ? undefined : game.play} fitContainer />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            {player(orientation)}
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="tabular-nums text-[11px] text-[var(--text-secondary)]">Ply {ply} / {maxPly}</span>
              <button type="button" className={control} aria-label="Flip board"
                onClick={() => setOrientation(orientation === "white" ? "black" : "white")}>
                <ArrowLeftRight className="h-3.5 w-3.5" /> Flip
              </button>
              <MoveNavigation
                ply={ply}
                maxPly={maxPly}
                onSelectPly={(next) => setHistoryPly(next === maxPly ? null : next)}
                disabled={busy || !!pendingBlunder || positions.length !== maxPly + 1}
              />
              {!pendingBlunder && (
                <button type="button" className={control} onClick={game.undo} disabled={!!historical || !game.canUndo}>
                  <Undo2 className="h-3.5 w-3.5" /> Undo turn
                </button>
              )}
            </div>
          </div>
          {error && <p role="alert" className="rounded-lg bg-rose-100 p-3 text-sm text-rose-900 dark:bg-rose-500/15 dark:text-rose-200">{error}</p>}
          <div role="status" className="flex items-center gap-1.5 text-sm text-[var(--text-secondary)]">
            {busy && <Loader2 className="h-4 w-4 animate-spin" />}
            {action === "move" ? "Thinking…" : action === "undo" ? "Restoring…" : action === "import" ? "Opening analysis…"
              : historical ? "Viewing move history" : pendingBlunder ? "Paused for a take-back"
              : position.game_over ? "Game over" : (feedback + " Your turn.").trim()}
          </div>
          {position.game_over && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-400 bg-emerald-100 p-3 text-sm text-emerald-900 dark:bg-emerald-500/15 dark:text-emerald-200">
              <strong>{position.result} {position.termination}</strong>
              <button type="button" disabled={!game.canAnalyze} onClick={game.analyze}
                className="inline-flex min-h-10 items-center gap-1.5 rounded-lg bg-emerald-800 px-3 font-semibold text-white disabled:opacity-50 dark:bg-emerald-400 dark:text-slate-950">
                <Microscope className="h-4 w-4" /> {ANALYZE_ACTION_LABEL} finished game
              </button>
            </div>
          )}
        </div>
      </div>
      <aside className="flex w-full shrink-0 flex-col gap-3 border-line bg-canvas p-3 pt-0 sm:p-4 sm:pt-0 lg:w-[400px] lg:overflow-y-auto lg:border-l lg:pt-4">
        <TakeBack game={game} />
        <h2 className="font-semibold">{coach.name} · {botElo} Elo</h2>
        <section className="flex min-h-32 max-h-[22rem] flex-col rounded-xl border border-line bg-surface p-3 lg:max-h-none lg:flex-1">
          <div className="mb-2 flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-[var(--text-secondary)]">
            <h2>Move History</h2>
            <span className="tabular-nums">{position.moves_san.length} plies</span>
          </div>
          {movePairs.length === 0 ? (
            <div className="flex flex-1 items-center justify-center text-xs text-[var(--text-secondary)]">
              No moves yet.
            </div>
          ) : (
            <div ref={historyRef} className="min-h-0 overflow-y-auto overscroll-contain pr-1 text-sm">
              <div className="grid grid-cols-[2.2rem_1fr_1fr] gap-y-1 font-mono">
                {movePairs.map((pair) => (
                  <div key={pair.moveNumber} className="contents">
                    <span className="text-[var(--text-secondary)] tabular-nums">
                      {pair.moveNumber}.
                    </span>
                    <span className="font-medium text-[var(--text-primary)]">
                      {pair.white}
                    </span>
                    <span className="text-[var(--text-secondary)]">
                      {pair.black ?? ""}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>
        {!position.game_over && (
          <details className="group shrink-0 rounded-xl border border-line bg-surface">
            <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-2 px-3 text-sm font-semibold hover:bg-elevated [&::-webkit-details-marker]:hidden">
              Match Controls
              <ChevronDown aria-hidden="true" className="h-4 w-4 group-open:rotate-180" />
            </summary>
            <div className="max-h-[min(46dvh,28rem)] space-y-3 overflow-y-auto overscroll-contain border-t border-line p-3">
              <div className="space-y-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3 text-xs">
                <span className="block font-semibold text-slate-900 dark:text-slate-100">
                  Reply engine (on-device)
                </span>
                <div className="grid grid-cols-2 gap-1.5">
                  <button
                    type="button"
                    aria-pressed={game.engineChoice === "maia3"}
                    disabled={game.blocked || !!pendingBlunder}
                    onClick={() => game.setEngineChoice("maia3")}
                    className={`inline-flex min-h-8 items-center justify-center gap-1 rounded-lg border px-2 font-semibold transition disabled:opacity-50 ${
                      game.engineChoice === "maia3"
                        ? "border-sky-500 bg-sky-100 text-sky-900 dark:border-sky-400 dark:bg-sky-500/20 dark:text-sky-200"
                        : "border-[var(--border-subtle)] bg-[var(--bg-panel)] hover:bg-[var(--bg-hover)]"
                    }`}
                  >
                    <Bot className="h-3.5 w-3.5 shrink-0" />
                    <span>{getMaia3TierLabel(game.resolvedMaia3TierId)}</span>
                  </button>
                  <button
                    type="button"
                    aria-pressed={game.engineChoice === "stockfish_local"}
                    disabled={game.blocked || !!pendingBlunder}
                    onClick={() => game.setEngineChoice("stockfish_local")}
                    className={`inline-flex min-h-8 items-center justify-center gap-1 rounded-lg border px-2 font-semibold transition disabled:opacity-50 ${
                      game.engineChoice === "stockfish_local"
                        ? "border-emerald-500 bg-emerald-100 text-emerald-900 dark:border-emerald-400 dark:bg-emerald-500/20 dark:text-emerald-200"
                        : "border-[var(--border-subtle)] bg-[var(--bg-panel)] hover:bg-[var(--bg-hover)]"
                    }`}
                  >
                    <Cpu className="h-3.5 w-3.5 shrink-0" />
                    <span>{getStockfishTierLabel(game.resolvedStockfishTierId)}</span>
                  </button>
                </div>
                {engineWarning && (
                  <div className="space-y-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300">
                    <div className="flex items-start gap-1.5">
                      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <span>{engineWarning.message}</span>
                    </div>
                    {engineWarning.requiresOptIn && (
                      <button
                        type="button"
                        onClick={() => game.updateEnginePrefs({ allowHeavyDownloads: true })}
                        className="inline-flex min-h-7 items-center rounded-md bg-blue-700 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-blue-800 dark:bg-blue-600 dark:hover:bg-blue-500"
                      >
                        Allow &gt;25 MB Downloads
                      </button>
                    )}
                  </div>
                )}
              </div>
              <MatchOptions {...game} disabled={game.blocked || !!pendingBlunder} />
              {!historical && <MaiaPrediction {...{ visible, game, coach, botElo, defaultElo }} />}
            </div>
          </details>
        )}
      </aside>
    </section>
  );
}
