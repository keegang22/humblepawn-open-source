/** Board toolbar (semantic arrow toggles, flip, ply navigation) and header (Active Recall, variation stepper, fullscreen). */
import {
  ArrowLeftRight,
  Brain,
  ChevronFirst,
  ChevronLast,
  ChevronLeft,
  ChevronRight,
  CornerUpLeft,
  Maximize2,
  Minimize2,
  Sparkles,
} from "lucide-react";
import { type GameDetailResponse } from "../types/api";

import type { Evaluation } from "./useEvaluation";
import type { Review } from "./useReview";
import type { WorkspaceControls } from "../workspace/useWorkspace";

export function BoardControls({ review, evaluation, activeGame }: {
  review: Review;
  evaluation: Evaluation;
  activeGame: GameDetailResponse | null;
}) {
  const { clampedPly, maxPly, goToPly, explorePosition, variationPlayback, isRecallLocked, setOrientation } = review;
  const {
    showRedArrows, showBlueArrows, showGreenArrows, setShowRedArrows, setShowBlueArrows, setShowGreenArrows,
  } = evaluation;
  const activePlySummary =
    clampedPly >= 1 && activeGame ? activeGame.plies[clampedPly - 1] : null;
  const isCritMistake =
    activePlySummary &&
    activePlySummary.best_san &&
    activePlySummary.best_uci !== activePlySummary.played_uci &&
    (activePlySummary.label === "inaccuracy" ||
      activePlySummary.label === "mistake" ||
      activePlySummary.label === "blunder");

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-2.5 py-1.5">
      {/* Left: Semantic Arrow Legend & Toggles */}
      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        {isCritMistake &&
          activePlySummary &&
          !explorePosition &&
          !variationPlayback &&
          !isRecallLocked && (
            <button
              type="button"
              onClick={() => goToPly(clampedPly - 1)}
              className="inline-flex items-center gap-1 rounded-full border border-emerald-400 bg-emerald-100 px-2 py-0.5 font-semibold text-emerald-900 transition hover:bg-emerald-200 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300 dark:hover:bg-emerald-500/25"
              title="Step back to view the green best-move arrow on the board before this move"
            >
              <Sparkles className="h-3 w-3" />
              Show best ({activePlySummary.best_san})
            </button>
          )}
        <button
          type="button"
          aria-pressed={showRedArrows}
          onClick={() => setShowRedArrows((v) => !v)}
          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-medium transition ${
            showRedArrows
              ? "border-rose-400 bg-rose-100 text-rose-900 dark:border-rose-500/45 dark:bg-rose-500/15 dark:text-rose-300"
              : "border-[var(--border-subtle)] text-slate-600 opacity-70 dark:text-slate-400"
          }`}
          title="Toggle Red Threat arrows"
        >
          <span className="h-2 w-2 rounded-full bg-rose-600 dark:bg-rose-500" />
          Threat
        </button>
        <button
          type="button"
          aria-pressed={showBlueArrows}
          onClick={() => setShowBlueArrows((v) => !v)}
          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-medium transition ${
            showBlueArrows
              ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-blue-500/45 dark:bg-blue-500/15 dark:text-blue-300"
              : "border-[var(--border-subtle)] text-slate-600 opacity-70 dark:text-slate-400"
          }`}
          title="Toggle Blue Plan arrows"
        >
          <span className="h-2 w-2 rounded-full bg-blue-600 dark:bg-blue-500" />
          Plan
        </button>
        <button
          type="button"
          aria-pressed={showGreenArrows}
          onClick={() => setShowGreenArrows((v) => !v)}
          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-medium transition ${
            showGreenArrows
              ? "border-emerald-400 bg-emerald-100 text-emerald-900 dark:border-emerald-500/45 dark:bg-emerald-500/15 dark:text-emerald-300"
              : "border-[var(--border-subtle)] text-slate-600 opacity-70 dark:text-slate-400"
          }`}
          title="Toggle Green Best-Move arrows"
        >
          <span className="h-2 w-2 rounded-full bg-emerald-600 dark:bg-emerald-500" />
          Best
        </button>
      </div>

      {/* Right: Flip Board + |< < > >| Move Navigation */}
      <div className="ml-auto flex items-center gap-1">
        <button
          type="button"
          onClick={() =>
            setOrientation((prev) => (prev === "white" ? "black" : "white"))
          }
          className="inline-flex h-8 items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2.5 text-xs font-medium text-slate-700 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-200 dark:hover:text-slate-100"
          title="Flip board (F)"
          aria-label="Flip board"
        >
          <ArrowLeftRight className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Flip</span>
        </button>

        <div className="mx-1 h-4 w-px bg-[var(--border-subtle)]" />

        <button
          type="button"
          onClick={() => goToPly(0)}
          disabled={clampedPly === 0 && !explorePosition}
          className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-[var(--bg-elevated)] text-slate-700 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 disabled:opacity-40 dark:text-slate-200 dark:hover:text-slate-100"
          title="First position (Home)"
          aria-label="First move"
        >
          <ChevronFirst className="h-4 w-4" />
        </button>
        <button
          type="button"
          onClick={() => goToPly(clampedPly - 1)}
          disabled={clampedPly === 0 && !explorePosition}
          className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-[var(--bg-elevated)] text-slate-700 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 disabled:opacity-40 dark:text-slate-200 dark:hover:text-slate-100"
          title="Previous move (Left Arrow)"
          aria-label="Previous move"
        >
          <ChevronLeft className="h-4 w-4" />
        </button>
        <button
          type="button"
          onClick={() => goToPly(clampedPly + 1)}
          disabled={clampedPly >= maxPly}
          className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-[var(--bg-elevated)] text-slate-700 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 disabled:opacity-40 dark:text-slate-200 dark:hover:text-slate-100"
          title="Next move (Right Arrow)"
          aria-label="Next move"
        >
          <ChevronRight className="h-4 w-4" />
        </button>
        <button
          type="button"
          onClick={() => goToPly(maxPly)}
          disabled={clampedPly >= maxPly}
          className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-[var(--bg-elevated)] text-slate-700 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 disabled:opacity-40 dark:text-slate-200 dark:hover:text-slate-100"
          title="Last position (End)"
          aria-label="Last move"
        >
          <ChevronLast className="h-4 w-4" />
        </button>
      </div>
    </div>
  );
}

export function BoardHeader({ review, controls }: { review: Review; controls: WorkspaceControls }) {
  const { isFullscreen, setIsFullscreen } = controls;
  const {
    activeRecallMode, setActiveRecallMode, variationPlayback, setVariationPlayback, handleReturnFromVariation,
  } = review;
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 px-1 sm:pl-10">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => setActiveRecallMode((prev) => !prev)}
          className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-[11px] font-semibold transition ${
            activeRecallMode
              ? "border-indigo-400 bg-indigo-100 text-indigo-900 shadow-xs dark:border-indigo-400/60 dark:bg-indigo-500/20 dark:text-indigo-300"
              : "border-[var(--border-subtle)] bg-[var(--bg-panel)] text-slate-700 hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-300 dark:hover:text-slate-100"
          }`}
          aria-pressed={activeRecallMode}
          title="Hide evaluations, arrows, and coaching on unreviewed key moments so you can find the move first"
        >
          <Brain className="h-3.5 w-3.5" />
          <span>Active Recall Mode</span>
          <span
            className={`rounded-full px-1.5 py-0.25 text-[10px] font-bold uppercase ${
              activeRecallMode
                ? "bg-indigo-700 text-white dark:bg-indigo-400 dark:text-slate-950"
                : "bg-[var(--bg-elevated)] text-slate-600 dark:text-slate-400"
            }`}
          >
            {activeRecallMode ? "ON" : "OFF"}
          </span>
        </button>

        {variationPlayback && (
          <div className="flex flex-wrap items-center gap-1.5 rounded-full border border-sky-400 bg-sky-100 px-2.5 py-1 text-[11px] text-sky-900 shadow-sm dark:border-sky-400/50 dark:bg-sky-500/15 dark:text-sky-200">
            <span className="font-semibold">
              {variationPlayback.purpose === "punishment"
                ? "Punishment Line"
                : variationPlayback.purpose === "better_plan"
                  ? "Better Plan Line"
                  : "Variation"}
            </span>
            <span className="font-mono text-[10px] text-sky-800 dark:text-sky-300">
              {variationPlayback.stepIndex >= 0
                ? `${variationPlayback.movesSan[variationPlayback.stepIndex]} (${variationPlayback.stepIndex + 1}/${variationPlayback.movesSan.length})`
                : `Start (0/${variationPlayback.movesSan.length})`}
            </span>
            <button
              type="button"
              disabled={variationPlayback.stepIndex < 0}
              onClick={() =>
                setVariationPlayback((prev) =>
                  prev
                    ? { ...prev, stepIndex: Math.max(-1, prev.stepIndex - 1) }
                    : null,
                )
              }
              className="inline-flex h-5 w-5 items-center justify-center rounded-full bg-sky-200 hover:bg-sky-300 disabled:opacity-35 dark:bg-sky-500/20 dark:hover:bg-sky-500/35"
              aria-label="Previous variation move"
            >
              <ChevronLeft className="h-3 w-3" />
            </button>
            <button
              type="button"
              disabled={
                variationPlayback.stepIndex >=
                variationPlayback.movesSan.length - 1
              }
              onClick={() =>
                setVariationPlayback((prev) =>
                  prev
                    ? {
                        ...prev,
                        stepIndex: Math.min(
                          prev.movesSan.length - 1,
                          prev.stepIndex + 1,
                        ),
                      }
                    : null,
                )
              }
              className="inline-flex h-5 w-5 items-center justify-center rounded-full bg-sky-200 hover:bg-sky-300 disabled:opacity-35 dark:bg-sky-500/20 dark:hover:bg-sky-500/35"
              aria-label="Next variation move"
            >
              <ChevronRight className="h-3 w-3" />
            </button>
            <button
              type="button"
              onClick={handleReturnFromVariation}
              className="inline-flex items-center gap-1 rounded-full bg-blue-700 px-2.5 py-0.5 text-[10px] font-bold text-white transition hover:bg-blue-800 dark:bg-sky-400 dark:text-slate-950 dark:hover:bg-sky-300"
            >
              <CornerUpLeft className="h-3 w-3" />
              Return to Game
            </button>
          </div>
        )}
      </div>

      {/* Fullscreen button positioned ABOVE the board-control bar (not in side panel) */}
      <button
        type="button"
        onClick={() => setIsFullscreen((v) => !v)}
        aria-pressed={isFullscreen}
        data-testid="fullscreen-toggle-btn"
        className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-2.5 text-[11px] font-semibold text-slate-700 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-200 dark:hover:text-slate-100 dark:focus-visible:ring-sky-400"
        title={isFullscreen ? "Exit Fullscreen (Esc)" : "Fullscreen Board"}
      >
        {isFullscreen ? (
          <>
            <Minimize2 className="h-3.5 w-3.5" />
            <span>Exit Fullscreen</span>
          </>
        ) : (
          <>
            <Maximize2 className="h-3.5 w-3.5" />
            <span>Fullscreen</span>
          </>
        )}
      </button>
    </div>
  );
}
