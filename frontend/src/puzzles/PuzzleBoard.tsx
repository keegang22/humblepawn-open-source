/** Interactive FSRS puzzle board handling single-shot move grading, optimistic preview, assisted reveals, and stale 404/409 locks. */
import { useMemo, useRef, useState } from "react";
import { Chess } from "chess.js";
import type { Square as Key } from "chess.js";
import type { DrawShape } from "../utils/boardInput";
import { ArrowRight, CheckCircle2, Eye, Loader2, RotateCcw, XCircle } from "lucide-react";
import { ApiError, submitDrillAttempt } from "../api/client";
import { ChessBoardView } from "../components/ChessBoardView";
import type { DrillAttemptResponse, DueDrillItem } from "../types/api";
import type { SubmitMove } from "../utils/boardInput";
import { computeLegalDests, parseUci } from "../utils/chessHelpers";
import { PuzzleExplanation, type ExplanationProps } from "./PuzzleExplanation";
import { ReviewSchedule } from "./ReviewSchedule";

interface Props extends ExplanationProps {
  activeDrill: DueDrillItem;
  busy: boolean;
  lock: (active: boolean) => void;
  assisted: boolean;
  reveal: () => void;
  onReviewed: () => void;
  next: () => void;
  more: boolean;
}

function formatMotif(raw: string | null): string {
  if (!raw) return "Critical Moment";
  return raw.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

const secondary = "inline-flex min-h-10 items-center gap-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-3 text-xs font-semibold text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] disabled:opacity-50";

export function PuzzleBoard({
  activeDrill, busy, lock, assisted, reveal, onReviewed, next, more, ...explanation
}: Props) {
  const [attemptResult, setAttemptResult] = useState<DrillAttemptResponse | null>(null);
  const [played, setPlayed] = useState<{ fen: string; move: [Key, Key] } | null>(null);
  const [showSolution, setShowSolution] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const inFlight = useRef(false);
  const submitting = !!played && !attemptResult;
  const board = useMemo(() => {
    const chess = new Chess(showSolution ? activeDrill.fen : played?.fen ?? activeDrill.fen);
    const legalDests = busy || stale || attemptResult ? new Map<Key, Key[]>() : computeLegalDests(chess);
    const arrows: DrawShape[] = [];
    const best = parseUci(activeDrill.best_uci);
    if (showSolution && best) {
      if (played && attemptResult?.submitted_uci !== activeDrill.best_uci) {
        arrows.push({ orig: played.move[0], dest: played.move[1], brush: attemptResult?.passed ? "blue" : "red" });
      }
      arrows.push({ orig: best.from, dest: best.to, brush: "green" });
    }
    return { fen: chess.fen(), turn: chess.turn(), check: chess.inCheck(), legalDests, arrows };
  }, [activeDrill, played, showSolution, busy, stale, attemptResult]);

  const handleUserMove: SubmitMove = async (from, to, promotion) => {
    // Ref guard blocks rapid double moves before React disables legalDests.
    if (inFlight.current || attemptResult || stale || busy) return;
    inFlight.current = true;
    setError(null);
    lock(true);
    try {
      const chess = new Chess(activeDrill.fen);
      const move = chess.move({ from, to, promotion });
      setPlayed({ fen: chess.fen(), move: [from, to] });
      setShowSolution(false);
      const result = await submitDrillAttempt(activeDrill.drill_id, {
        move_uci: move.lan, assisted, expected_due_at: activeDrill.next_due_at,
      });
      setAttemptResult(result);
      onReviewed();
    } catch (problem) {
      setPlayed(null);
      // Lock card if the server schedule moved (409) or the drill was deleted (404).
      if (problem instanceof ApiError && (problem.status === 409 || problem.status === 404)) setStale(true);
      setError(problem instanceof Error ? problem.message : "Could not save this attempt.");
    } finally {
      inFlight.current = false;
      lock(false);
    }
  };

  return (
    <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]">
      <div className="mx-auto flex w-full max-w-[560px] flex-col items-center rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-3 sm:p-4">
        <p className="mb-3 w-full text-sm font-semibold">
          {showSolution && attemptResult ? "Compare moves" : played ? "Your move" : "Find the best move"}
          {" · "}<span className="capitalize">{activeDrill.mover}</span>
        </p>
        <ChessBoardView
          fen={board.fen} orientation={activeDrill.mover} turnColor={board.turn === "w" ? "white" : "black"}
          lastMove={showSolution ? undefined : played?.move} check={board.check} legalDests={board.legalDests}
          autoShapes={board.arrows} onUserMove={handleUserMove} fitContainer
        />
        <ReviewSchedule drill={activeDrill} result={attemptResult} />
      </div>
      <div className="flex flex-col gap-4">
        <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-5 space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-full border border-rose-400 bg-rose-100 px-2.5 py-0.5 text-xs font-medium text-rose-900 dark:border-rose-500/30 dark:bg-rose-500/15 dark:text-rose-300">
              {formatMotif(activeDrill.motif)}
            </span>
            {activeDrill.game_phase && (
              <span className="rounded-full bg-[var(--bg-elevated)] px-2.5 py-0.5 text-xs capitalize text-slate-700 dark:text-slate-300">
                {activeDrill.game_phase}
              </span>
            )}
            {activeDrill.win_pct_drop !== null && (
              <span className="rounded-full bg-[var(--bg-elevated)] px-2.5 py-0.5 text-xs tabular-nums text-slate-600 dark:text-slate-400">
                Win chance fell {activeDrill.win_pct_drop.toFixed(1)} points
              </span>
            )}
          </div>

          <div>
            <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
              {attemptResult ? "Your result" : "Find the best move"}
            </h2>
            <p className="mt-1 text-xs text-slate-600 dark:text-slate-400">
              {activeDrill.white ?? "White"} vs {activeDrill.black ?? "Black"}
              {activeDrill.opening_name ? ` · ${activeDrill.opening_name}` : ""}
              {activeDrill.played_san ? ` · In game you played ${activeDrill.played_san}` : ""}
            </p>
          </div>

          {/* Attempt Feedback */}
          {submitting && (
            <div className="flex items-center gap-2 rounded-xl border border-sky-400 bg-sky-100 px-4 py-3 text-xs text-sky-900 dark:border-sky-500/30 dark:bg-sky-500/10 dark:text-sky-300">
              <Loader2 className="h-4 w-4 animate-spin" />
              Checking your move…
            </div>
          )}

          {attemptResult && (
            <div
              role="status" className={`rounded-xl border p-4 text-sm ${
                attemptResult.passed
                  ? "border-emerald-400 bg-emerald-100 text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/10 dark:text-emerald-200"
                  : "border-rose-400 bg-rose-100 text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-200"
              }`}
            >
              <div className="flex items-center gap-2 font-semibold">
                {attemptResult.passed ? (
                  <CheckCircle2 className="h-4 w-4 text-emerald-700 dark:text-emerald-400" />
                ) : (
                  <XCircle className="h-4 w-4 text-rose-700 dark:text-rose-400" />
                )}
                <span>
                  {attemptResult.passed
                    ? `Passed! ${attemptResult.submitted_san} is on target.`
                    : `Try ${attemptResult.best_san} instead of ${attemptResult.submitted_san}.`}
                </span>
              </div>
              <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] opacity-90">
                <span>FSRS · {attemptResult.rating === "good" ? "Good" : "Again"}</span>
                <span>Best move: {attemptResult.best_san}</span>
                {attemptResult.win_pct_loss_vs_best !== null && (
                  <span>
                    Win chance lost · {attemptResult.win_pct_loss_vs_best.toFixed(1)} points
                  </span>
                )}
              </div>
            </div>
          )}

          {showSolution && (
            <div className="rounded-xl border border-emerald-400 bg-emerald-100 px-4 py-3 text-xs text-emerald-900 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300">
              Solution: <strong>{activeDrill.best_san ?? activeDrill.best_uci}</strong> (highlighted in green on the board).
            </div>
          )}
          {assisted && (
            <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
              The solution was revealed. FSRS will schedule this as “Again” even if you play the best move.
            </p>
          )}
          {error && <p role="alert" className="text-sm text-rose-900 dark:text-rose-300">{error}</p>}
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className={secondary} disabled={busy || stale}
              aria-pressed={showSolution} onClick={() => {
                if (!attemptResult && !showSolution) reveal();
                setShowSolution(value => !value);
              }}>
              {attemptResult ? <RotateCcw className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              {attemptResult ? showSolution ? "View my move" : "Compare moves" : showSolution ? "Hide Solution" : "Show Solution"}
            </button>
            {(attemptResult || more) && (
              <button type="button" onClick={next} disabled={busy}
                className="inline-flex min-h-10 items-center gap-1.5 rounded-lg bg-blue-700 px-3.5 text-xs font-semibold text-white hover:bg-blue-800 disabled:opacity-50 dark:bg-blue-600 dark:hover:bg-blue-500">
                {!attemptResult ? "Skip for now" : more ? "Next Puzzle" : "Refresh queue"}
                <ArrowRight className="h-4 w-4" />
              </button>
            )}
          </div>
        </div>
        {attemptResult && <PuzzleExplanation drill={activeDrill} lock={lock} {...explanation} />}
      </div>
    </div>
  );
}
