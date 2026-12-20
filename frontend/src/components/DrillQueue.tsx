/** Spaced-repetition puzzle queue (FSRS) with skip rotation, assisted-reveal tracking, and idle wake-up polling. */
import { useEffect, useState } from "react";
import { CheckCircle2, Dumbbell, Loader2, RefreshCw } from "lucide-react";
import { fetchDueDrills } from "../api/client";
import { ANALYSIS_NAV_LABEL, PUZZLES_NAV_LABEL, STATS_NAV_LABEL } from "../config/brand";
import { PuzzleBoard } from "../puzzles/PuzzleBoard";
import type { ExplanationProps } from "../puzzles/PuzzleExplanation";
import { ReviewTime } from "../puzzles/ReviewSchedule";
import type { DueDrillsResponse } from "../types/api";

interface DrillQueueProps extends ExplanationProps {
  onBackToAnalysis: () => void;
}

export function DrillQueue({ onBackToAnalysis, ...explanation }: DrillQueueProps) {
  const [queue, setQueue] = useState<DueDrillsResponse | null>(null);
  const [generation, reload] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, lock] = useState(false);
  const [completed, setCompleted] = useState<string | null>(null);
  const [seen, setSeen] = useState<Set<string>>(() => new Set());
  const active = queue?.drills[0];
  const remaining = queue?.total_due;

  function refresh() {
    setLoading(true);
    setError(null);
    reload(value => value + 1);
  }

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    fetchDueDrills(50, signal).then(result => {
      if (!signal.aborted) {
        setCompleted(null);
        setQueue(result);
      }
    }).catch((problem: unknown) => {
      if (!signal.aborted) setError(problem instanceof Error ? problem.message : "Could not open the queue.");
    }).finally(() => {
      if (!signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [generation]);

  // An idle queue should update when a learning step becomes due, including after sleep.
  useEffect(() => {
    if (active || loading || error || !queue?.next_review_at) return;
    const ms = Date.parse(queue.next_review_at) - Date.now();
    if (!Number.isFinite(ms)) return;
    // Clamp to 32-bit signed int max so setTimeout cannot overflow and fire immediately.
    const timer = window.setTimeout(refresh, Math.max(10000, Math.min(ms + 1000, 2147483647)));
    return () => window.clearTimeout(timer);
  }, [active, loading, error, queue]);

  function next() {
    if (!queue || queue.drills.length <= 1) {
      refresh();
      return;
    }
    const [current, ...rest] = queue.drills;
    const reviewed = completed === current.drill_id;
    setQueue({ ...queue, drills: reviewed ? rest : [...rest, current] });
  }

  function markReviewed() {
    if (!queue || !active) return;
    setCompleted(active.drill_id);
    setQueue({ ...queue, total_due: Math.max(0, queue.total_due - 1) });
  }

  return (
    <div className="flex-1 overflow-y-auto p-4 sm:p-6">
      <div className="mx-auto max-w-5xl space-y-5">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-5 py-4">
          <div className="flex items-center gap-2.5">
            <Dumbbell className="h-5 w-5 text-sky-700 dark:text-sky-400" />
            <div>
              <h1 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
                {PUZZLES_NAV_LABEL}
              </h1>
              <p className="text-xs text-slate-600 dark:text-slate-400">
                Practice critical positions from your games. FSRS schedules each review.
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <span className="rounded-full border border-sky-400 bg-sky-100 px-3 py-1 text-xs font-semibold tabular-nums text-sky-900 dark:border-sky-500/30 dark:bg-sky-500/10 dark:text-sky-400">
              {loading || error || remaining === undefined ? "Queue" : `${remaining} ${remaining === 1 ? "Puzzle" : "Puzzles"} Due`}
            </span>
            <button
              type="button"
              onClick={refresh}
              disabled={loading || busy}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 text-xs font-medium text-slate-700 hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-300 dark:hover:text-slate-100"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              <span>Refresh</span>
            </button>
          </div>
        </div>

        {error && (
          <div role="alert" className="rounded-xl border border-rose-400 bg-rose-100 px-4 py-3 text-xs text-rose-900 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
            {error}
          </div>
        )}

        {error ? null : loading ? (
          <div className="flex items-center justify-center rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-12 text-sm text-slate-600 dark:text-slate-400">
            <Loader2 className="mr-2 h-4 w-4 animate-spin text-sky-700 dark:text-sky-400" />
            Loading due puzzles…
          </div>
        ) : !active ? (
          <div className="rounded-2xl border border-dashed border-[var(--border-strong)] bg-[var(--bg-panel)] p-8 text-center">
            <CheckCircle2 className="mx-auto h-8 w-8 text-emerald-700 dark:text-emerald-400" />
            <h2 className="mt-3 text-base font-semibold">No puzzles due</h2>
            <p className="mt-1 text-sm text-[var(--text-secondary)]">
              {queue?.next_review_at
                ? <>Next review · <ReviewTime time={queue.next_review_at} /></>
                : <>Analyze a saved game or import games in {STATS_NAV_LABEL} to find positions to practice.</>}
            </p>
            <button type="button" onClick={onBackToAnalysis}
              className="mt-4 min-h-10 rounded-lg bg-blue-700 px-4 text-xs font-semibold text-white hover:bg-blue-800 dark:bg-blue-600 dark:hover:bg-blue-500">
              Back to {ANALYSIS_NAV_LABEL}
            </button>
          </div>
        ) : (
          <PuzzleBoard key={active.drill_id} activeDrill={active}
            {...{ busy, lock, next }} {...explanation}
            more={(queue?.drills.length ?? 0) > 1}
            // Key assisted state by next_due_at so rescheduled reviews reset cleanly.
            assisted={seen.has(active.drill_id + active.next_due_at)}
            reveal={() => setSeen(previous => new Set(previous).add(active.drill_id + active.next_due_at))}
            onReviewed={markReviewed}
          />
        )}
      </div>
    </div>
  );
}
