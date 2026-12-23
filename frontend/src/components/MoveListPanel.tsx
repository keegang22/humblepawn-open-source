/** Game opening header, per-side accuracy cards, critical-move filter, and auto-scrolling move-pair table. */
import { useEffect, useMemo, useRef, useState } from "react";
import { BookOpen, Clock, Filter, Play, Sparkles, Trophy } from "lucide-react";
import { ANALYZE_ACTION_LABEL, GUIDE_PATH, HOME_DESCRIPTION, HOME_HEADING, PGN_PATH, PUZZLES_PATH } from "../config/brand";
import type { GameDetailResponse, MoveLabel, PlySummary, Side } from "../types/api";
import type { ScratchpadPly } from "../analysis/scratchpad";
import {
  MOVE_LABEL_META,
  countLabelsForSide,
  formatAccuracy,
  formatClock,
  getDisplaySymbol,
  groupPliesIntoPairs,
} from "../utils/chessHelpers";

interface MoveListPanelProps {
  game: GameDetailResponse | null;
  currentPly: number;
  isAnalyzing: boolean;
  onSelectPly: (ply: number) => void;
  onAnalyzeGame: () => void;
  onOpenLinkedAccounts?: () => void;
  onOpenPastePgn?: () => void;
  compact?: boolean;
  hideSpoilersForPly?: number | null;
}

const BADGE_ORDER: MoveLabel[] = [
  "brilliant",
  "great",
  "inaccuracy",
  "mistake",
  "blunder",
];

function AccuracyCard({
  side,
  playerName,
  accuracy,
  counts,
  isUser,
  isWinner,
}: {
  side: Side;
  playerName: string;
  accuracy: number | null;
  counts: ReturnType<typeof countLabelsForSide>;
  isUser: boolean;
  isWinner: boolean;
}) {
  return (
    <div
      className={`rounded-xl border p-3 transition ${
        isUser
          ? "border-sky-500/40 bg-sky-500/8"
          : "border-[var(--border-subtle)] bg-[var(--bg-elevated)]"
      }`}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <span
            className={`inline-block h-3.5 w-3.5 shrink-0 rounded-sm border ${
              side === "white"
                ? "border-slate-400 bg-slate-100"
                : "border-slate-500 bg-slate-900"
            }`}
          />
          <span className="truncate text-xs font-semibold text-[var(--text-primary)]">
            {playerName}
          </span>
          {isWinner && (
            <Trophy className="h-3 w-3 shrink-0 text-amber-700 dark:text-amber-400" aria-label="Winner" />
          )}
        </div>
        {isUser && (
          <span className="rounded bg-sky-100 px-1.5 py-0.5 text-[10px] font-semibold text-sky-900 dark:bg-sky-500/20 dark:text-sky-400">
            You
          </span>
        )}
      </div>

      <div className="mt-2 flex items-baseline justify-between">
        <span className="text-[11px] uppercase tracking-wider text-[var(--text-muted)]">
          Accuracy
        </span>
        <span className="text-xl font-bold tabular-nums tracking-tight text-[var(--text-primary)]">
          {accuracy === null ? "—" : `${formatAccuracy(accuracy)}%`}
        </span>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-1">
        {BADGE_ORDER.map((labelKey) => {
          const count = counts[labelKey];
          if (count === 0) return null;
          const meta = MOVE_LABEL_META[labelKey];
          return (
            <span
              key={labelKey}
              className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-semibold tabular-nums ${meta.badgeClass}`}
              title={`${meta.shortName}: ${count}`}
            >
              <span>{meta.symbol}</span>
              <span>{count}</span>
            </span>
          );
        })}
      </div>
    </div>
  );
}

function MoveCell({
  plyItem,
  active,
  hideSpoiler,
  onSelect,
  activeRef,
}: {
  plyItem: PlySummary | undefined;
  active: boolean;
  hideSpoiler?: boolean;
  onSelect: (ply: number) => void;
  activeRef: React.RefObject<HTMLButtonElement | null>;
}) {
  if (!plyItem) {
    return <div className="flex-1" />;
  }

  const meta = !hideSpoiler && plyItem.label ? MOVE_LABEL_META[plyItem.label] : null;
  const symbol = hideSpoiler ? "" : getDisplaySymbol(plyItem.label, plyItem.symbol);
  const clock = formatClock(plyItem.clock_seconds);

  return (
    <button
      ref={active ? activeRef : undefined}
      type="button"
      onClick={() => onSelect(plyItem.ply)}
      className={`group flex min-w-0 flex-1 items-center justify-between gap-1.5 rounded-md px-2 py-1.5 text-left text-xs transition ${
        active
          ? "bg-sky-500/20 text-[var(--text-primary)] ring-1 ring-inset ring-sky-500/60 font-semibold"
          : plyItem.is_critical
            ? "bg-[var(--bg-elevated)]/80 text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
            : "text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
      }`}
    >
      <span className="flex min-w-0 items-center gap-1.5">
        <span className="font-mono text-[13px] truncate">
          {plyItem.played_san}
        </span>
        {symbol && meta ? (
          <span
            className={`shrink-0 rounded px-1 py-0.25 text-[10px] font-bold leading-4 ${meta.badgeClass}`}
            title={`${meta.shortName}${
              plyItem.win_pct_drop !== null
                ? ` (-${plyItem.win_pct_drop.toFixed(1)}% Win%)`
                : ""
            }`}
          >
            {symbol}
          </span>
        ) : !hideSpoiler && plyItem.label === "best" && plyItem.is_critical ? (
          <span
            className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-400"
            title="Best move"
          />
        ) : null}
      </span>

      {clock && (
        <span className="hidden shrink-0 items-center gap-0.5 text-[10px] tabular-nums text-[var(--text-muted)] xl:inline-flex">
          <Clock className="h-2.5 w-2.5" />
          {clock}
        </span>
      )}
    </button>
  );
}

export function ScratchpadMoveList({ moves, currentPly, onSelectPly }: {
  moves: ScratchpadPly[];
  currentPly: number;
  onSelectPly: (ply: number) => void;
}) {
  return (
    <section className="min-w-0 p-3" aria-label="Scratchpad moves">
      <h2 className="mb-2 text-sm font-semibold text-ink">Scratchpad</h2>
      <ol className="space-y-1">
        {moves.map((white, index) => {
          if (index % 2 !== 0) return null;
          const black = moves[index + 1];
          return (
            <li key={white.ply} className="grid grid-cols-[3rem_minmax(0,1fr)_minmax(0,1fr)] items-center gap-1">
              <span className="px-1 text-right text-xs tabular-nums text-ink-secondary">{index / 2 + 1}.</span>
              {(black ? [white, black] : [white]).map((move) => (
                <button key={move.ply} type="button"
                  aria-label={`${index / 2 + 1}${move === white ? "." : "..."} ${move.san}`}
                  aria-current={move.ply === currentPly ? "step" : undefined}
                  onClick={() => onSelectPly(move.ply)}
                  className={`min-h-8 min-w-0 break-all rounded-md border px-2 text-left text-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus ${
                    move.ply === currentPly
                      ? "border-line-strong bg-interactive font-semibold text-ink"
                      : "border-transparent text-ink hover:bg-elevated"
                  }`}
                >
                  {move.san}
                </button>
              ))}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

export function MoveListPanel({
  game,
  currentPly,
  isAnalyzing,
  onSelectPly,
  onAnalyzeGame,
  onOpenLinkedAccounts,
  onOpenPastePgn,
  compact = false,
  hideSpoilersForPly = null,
}: MoveListPanelProps) {
  const [onlyCritical, setOnlyCritical] = useState(false);
  const activeMoveRef = useRef<HTMLButtonElement | null>(null);
  const moveTableRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const table = moveTableRef.current;
    if (!table) return;

    function showActiveMove() {
      const move = activeMoveRef.current;
      if (!move || !table || table.clientHeight === 0) return;
      const viewport = table.getBoundingClientRect();
      const row = move.getBoundingClientRect();
      if (row.top < viewport.top) table.scrollTop += row.top - viewport.top;
      else if (row.bottom > viewport.bottom) table.scrollTop += row.bottom - viewport.bottom;
    }

    showActiveMove();
    // A hidden study panel lays out again when its tab is selected.
    const observer = new ResizeObserver(showActiveMove);
    observer.observe(table);
    return () => observer.disconnect();
  }, [currentPly, onlyCritical, game?.game_id]);

  const movePairs = useMemo(
    () => (game ? groupPliesIntoPairs(game.plies) : []),
    [game],
  );

  const whiteCounts = useMemo(
    () => (game ? countLabelsForSide(game.plies, "white") : countLabelsForSide([], "white")),
    [game],
  );

  const blackCounts = useMemo(
    () => (game ? countLabelsForSide(game.plies, "black") : countLabelsForSide([], "black")),
    [game],
  );

  const filteredPairs = useMemo(() => {
    if (!onlyCritical) return movePairs;
    return movePairs.filter(
      (pair) => pair.white?.is_critical || pair.black?.is_critical,
    );
  }, [movePairs, onlyCritical]);

  if (!game) {
    return (
      <section
        className={
          compact
            ? "flex flex-1 flex-col bg-[var(--bg-panel)] p-5"
            : "flex h-full w-full flex-col border-l border-[var(--border-subtle)] bg-[var(--bg-panel)] p-5 lg:w-[360px] xl:w-[400px] shrink-0"
        }
      >
        <div className="flex flex-1 flex-col items-center justify-center rounded-xl border border-dashed border-[var(--border-subtle)] p-6 text-center">
          <Sparkles className="h-8 w-8 text-sky-700 dark:text-sky-400/70" />
          <h1 className="mt-3 text-base font-semibold">{HOME_HEADING}</h1>
          <p className="mt-2 text-sm leading-relaxed text-[var(--text-secondary)]">{HOME_DESCRIPTION}</p>
          <div className="mt-2 flex flex-col items-center gap-1.5 text-xs">
            {onOpenLinkedAccounts && (
              <button
                type="button"
                onClick={onOpenLinkedAccounts}
                className="font-semibold text-sky-800 underline hover:text-sky-950 dark:text-sky-400 dark:hover:text-sky-300"
              >
                Settings → Linked Chess Accounts
              </button>
            )}
            {onOpenPastePgn && (
              <button
                type="button"
                onClick={onOpenPastePgn}
                className="font-semibold text-emerald-800 underline hover:text-emerald-950 dark:text-emerald-400 dark:hover:text-emerald-300"
              >
                Paste a PGN
              </button>
            )}
            <a className="mt-2 underline underline-offset-4" href={GUIDE_PATH}>
              How to analyze your first game
            </a>
            <a className="underline underline-offset-4" href={PGN_PATH}>Stockfish PGN analysis</a>
            <a className="underline underline-offset-4" href={PUZZLES_PATH}>Chess puzzles from your games</a>
          </div>
        </div>
      </section>
    );
  }

  const openingTitle = game.opening_name ?? "Opening not identified";
  const currentSummary = currentPly >= 1 ? game.plies[currentPly - 1] : null;
  const hideCurrentSpoiler =
    hideSpoilersForPly !== null && currentSummary?.ply === hideSpoilersForPly;
  const currentMeta =
    !hideCurrentSpoiler && currentSummary?.label
      ? MOVE_LABEL_META[currentSummary.label]
      : null;

  return (
    <section
      className={
        compact
          ? `flex w-full flex-col bg-[var(--bg-panel)] ${
              game.is_analyzed ? "shrink-0" : "min-h-0 flex-1 overflow-hidden"
            }`
          : "flex w-full min-w-0 flex-col bg-surface"
      }
    >
      {/* Opening & Accuracy Header */}
      <div className="shrink-0 space-y-3 border-b border-[var(--border-subtle)] p-3.5">
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-2.5">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5 text-[11px] font-medium text-[var(--text-muted)]">
                <BookOpen className="h-3.5 w-3.5 text-sky-700 dark:text-sky-400" />
                <span>Opening</span>
                {game.opening_eco && (
                  <span className="rounded bg-sky-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-sky-900 dark:bg-sky-500/15 dark:text-sky-400">
                    {game.opening_eco}
                  </span>
                )}
              </div>
              <div className="mt-0.5 truncate text-sm font-semibold text-[var(--text-primary)]">
                {openingTitle}
              </div>
            </div>
            <span className="shrink-0 rounded-md bg-[var(--bg-panel)] px-2 py-1 font-mono text-xs font-bold text-[var(--text-primary)] border border-[var(--border-subtle)]">
              {game.result}
            </span>
          </div>
          {(game.time_control || game.engine_version) && (
            <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[10px] text-[var(--text-muted)]">
              {game.time_control && <span>TC: {game.time_control}</span>}
              <span className="uppercase">{game.source}</span>
              {game.engine_version && <span>{game.engine_version}</span>}
            </div>
          )}
        </div>

        {/* White & Black Accuracy Cards */}
        <div className="grid grid-cols-2 gap-2">
          <AccuracyCard
            side="white"
            playerName={game.white}
            accuracy={game.white_accuracy}
            counts={whiteCounts}
            isUser={game.user_color === "white"}
            isWinner={game.result === "1-0"}
          />
          <AccuracyCard
            side="black"
            playerName={game.black}
            accuracy={game.black_accuracy}
            counts={blackCounts}
            isUser={game.user_color === "black"}
            isWinner={game.result === "0-1"}
          />
        </div>

        {!game.is_analyzed && (
          <button
            type="button"
            disabled={isAnalyzing}
            onClick={onAnalyzeGame}
            className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-blue-700 px-3 py-2 text-xs font-semibold text-white transition hover:bg-blue-800 disabled:opacity-50 dark:bg-blue-600 dark:hover:bg-blue-500"
          >
            <Play className="h-3.5 w-3.5" />
            {isAnalyzing ? "Analyzing Game..." : `${ANALYZE_ACTION_LABEL} with Stockfish 19`}
          </button>
        )}

        {/* Active Move Quick Summary Strip */}
        {currentSummary && game.is_analyzed && currentMeta && (
          <div className="flex items-center justify-between gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2.5 py-1.5 text-xs">
            <div className="flex items-center gap-1.5 min-w-0">
              <span className="font-mono font-semibold text-[var(--text-primary)]">
                {Math.ceil(currentSummary.ply / 2)}
                {currentSummary.mover === "white" ? "." : "..."}{" "}
                {currentSummary.played_san}
              </span>
              <span
                className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${currentMeta.badgeClass}`}
              >
                {currentMeta.symbol
                  ? `${currentMeta.symbol} ${currentMeta.shortName}`
                  : currentMeta.shortName}
              </span>
            </div>
            {currentSummary.best_san &&
              currentSummary.best_uci !== currentSummary.played_uci && (
                <span className="shrink-0 text-[11px] font-semibold text-emerald-800 dark:text-emerald-400">
                  Best: <span className="font-mono">{currentSummary.best_san}</span>
                </span>
              )}
          </div>
        )}
      </div>

      {/* Moves List Header & Filter */}
      <div className="flex shrink-0 items-center justify-between border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3.5 py-2">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
          Moves ({game.plies.length} plies)
        </span>
        {game.is_analyzed && (
          <button
            type="button"
            onClick={() => setOnlyCritical((v) => !v)}
            className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium transition ${
              onlyCritical
                ? "border border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-400"
                : "text-[var(--text-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            }`}
          >
            <Filter className="h-3 w-3" />
            {onlyCritical
              ? `Key (${game.critical_moments.length})`
              : "All Moves"}
          </button>
        )}
      </div>

      {/* Move Pairs Table */}
      <div
        ref={moveTableRef}
        className={`overflow-y-auto p-2 space-y-0.5 ${
          compact && game.is_analyzed ? "max-h-[196px]" : "max-h-[55dvh] min-h-0 flex-1"
        }`}
      >
        {filteredPairs.length === 0 ? (
          <div className="p-6 text-center text-xs text-[var(--text-muted)]">
            {onlyCritical
              ? "No critical turning points flagged in this game."
              : "No moves found."}
          </div>
        ) : (
          filteredPairs.map((pair) => (
            <div
              key={pair.moveNumber}
              className="flex items-center gap-1 rounded-md px-1"
            >
              <span className="w-8 shrink-0 text-right font-mono text-[11px] text-[var(--text-muted)] tabular-nums pr-1">
                {pair.moveNumber}.
              </span>
              <MoveCell
                plyItem={pair.white}
                active={pair.white?.ply === currentPly}
                hideSpoiler={
                  hideSpoilersForPly !== null &&
                  pair.white?.ply === hideSpoilersForPly
                }
                onSelect={onSelectPly}
                activeRef={activeMoveRef}
              />
              <MoveCell
                plyItem={pair.black}
                active={pair.black?.ply === currentPly}
                hideSpoiler={
                  hideSpoilersForPly !== null &&
                  pair.black?.ply === hideSpoilersForPly
                }
                onSelect={onSelectPly}
                activeRef={activeMoveRef}
              />
            </div>
          ))
        )}
      </div>
    </section>
  );
}
