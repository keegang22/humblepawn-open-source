/** Active Play AI match view combining Chessground, take-back pause card, browser Maia-3 preview, and move history. */
import { useEffect, useRef } from "react";
import { ArrowLeft, ArrowLeftRight, Loader2, Microscope, Undo2 } from "lucide-react";
import { ChessBoardView } from "../components/ChessBoardView";
import { EngineDownloadBanner } from "../components/EngineDownloadBanner";
import { ANALYZE_ACTION_LABEL, PLAY_AI_NAV_LABEL } from "../config/brand";
import type { CoachRegistryEntry, Side } from "../types/api";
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
  const botElo = match.settings.bot_elo ?? coach.engine_config.default_elo;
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
        {!mine && badge && (
          <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${badge.classes}`}>
            <badge.Icon className="h-3 w-3" />{badge.label}
          </span>
        )}
      </div>
    );
  }

  return (
    <section aria-label="Live match" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto xl:flex-row xl:overflow-hidden">
      <div className="flex min-w-0 shrink-0 flex-col items-center p-3 sm:p-4 xl:min-h-0 xl:flex-1 xl:overflow-y-auto">
        <div className="my-auto flex w-full max-w-[min(640px,max(300px,calc(100dvh-240px)))] flex-col gap-2">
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
          <ChessBoardView {...board} orientation={orientation} onUserMove={game.play} fitContainer />
          <div className="flex flex-wrap items-center justify-between gap-2">
            {player(orientation)}
            <div className="flex gap-1.5">
              <button type="button" className={control} aria-label="Flip board"
                onClick={() => setOrientation(orientation === "white" ? "black" : "white")}>
                <ArrowLeftRight className="h-3.5 w-3.5" /> Flip
              </button>
              {!pendingBlunder && (
                <button type="button" className={control} onClick={game.undo} disabled={!game.canUndo}>
                  <Undo2 className="h-3.5 w-3.5" /> Undo turn
                </button>
              )}
            </div>
          </div>
          {error && <p role="alert" className="rounded-lg bg-rose-100 p-3 text-sm text-rose-900 dark:bg-rose-500/15 dark:text-rose-200">{error}</p>}
          <div role="status" className="flex items-center gap-1.5 text-sm text-[var(--text-secondary)]">
            {busy && <Loader2 className="h-4 w-4 animate-spin" />}
            {action === "move" ? "Thinking…" : action === "undo" ? "Restoring…" : action === "import" ? "Opening analysis…"
              : pendingBlunder ? "Paused for a take-back" : position.game_over ? "Game over" : (feedback + " Your turn.").trim()}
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
      <aside className="flex w-full shrink-0 flex-col gap-3 border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4 xl:w-[350px] xl:overflow-y-auto xl:border-l 2xl:w-[400px]">
        <TakeBack game={game} />
        <h2 className="font-semibold">{coach.name} · {botElo} Elo</h2>
        {!position.game_over && (
          <>
            <MatchOptions {...game} disabled={game.blocked || !!pendingBlunder} />
            <MaiaPrediction {...{ visible, game, coach, botElo, defaultElo }} />
          </>
        )}
    <section className="flex min-h-[120px] max-h-72 flex-col rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
      <div className="mb-2 flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-[var(--text-secondary)]">
        <span>Move History</span>
        <span className="tabular-nums">{position.moves_san.length} plies</span>
      </div>
      {movePairs.length === 0 ? (
        <div className="flex flex-1 items-center justify-center text-xs text-[var(--text-secondary)]">
          No moves yet.
        </div>
      ) : (
        <div ref={historyRef} className="overflow-y-auto pr-1 text-sm">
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
      </aside>
    </section>
  );
}
