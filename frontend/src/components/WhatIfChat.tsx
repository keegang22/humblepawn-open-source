/** Multi-turn What-If refutation drawer for alternative moves with before/after board toggles and clickable variations. */
import { useEffect, useRef } from "react";
import {
  FlaskConical,
  Loader2,
  RotateCcw,
  Send,
  X,
} from "lucide-react";
import type {
  BoardStateRef,
  ChatMessage,
  CitedVariation,
  WhatIfResponse,
} from "../types/api";
import {
  MOVE_LABEL_META,
  formatWinPct,
  type VariationPlaybackState,
} from "../utils/chessHelpers";
import { CitedVariationList, VerificationBadge } from "./CoachSidebar";

interface WhatIfThreadTurn {
  id: string;
  question: string;
  response: WhatIfResponse;
}

export interface WhatIfThreadState {
  key: string;
  gameId: string;
  fenBefore: string;
  fenAfter: string;
  basePly: number;
  candidateMoveUci: string;
  candidateMoveSan: string;
  draftQuestion: string;
  history: ChatMessage[];
  turns: WhatIfThreadTurn[];
  latestResponse: WhatIfResponse | null;
  error: string | null;
}

interface WhatIfChatProps {
  activeThread: WhatIfThreadState | null;
  hasActiveGame: boolean;
  isSubmitting: boolean;
  viewBoardState: BoardStateRef;
  onChangeViewBoardState: (state: BoardStateRef) => void;
  onDraftChange: (value: string) => void;
  onSubmit: () => void;
  onCloseWhatIf: () => void;
  variationPlayback: VariationPlaybackState | null;
  onSelectVariationMove: (
    thread: WhatIfThreadState,
    response: WhatIfResponse,
    variation: CitedVariation,
    variationIndex: number,
    stepIndex: number,
  ) => void;
}

export function WhatIfChat({
  activeThread,
  hasActiveGame,
  isSubmitting,
  viewBoardState,
  onChangeViewBoardState,
  onDraftChange,
  onSubmit,
  onCloseWhatIf,
  variationPlayback,
  onSelectVariationMove,
}: WhatIfChatProps) {
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const latestTurnRef = useRef<HTMLDivElement | null>(null);
  const activeThreadKey = activeThread?.key ?? null;
  const activeTurnsCount = activeThread?.turns.length ?? 0;

  useEffect(() => {
    const container = scrollContainerRef.current;
    if (!container || !activeThreadKey) return;
    if (isSubmitting) {
      container.scrollTo({ top: container.scrollHeight, behavior: "smooth" });
      return;
    }
    if (activeTurnsCount === 0) return;
    const latestTurnEl = latestTurnRef.current;
    if (latestTurnEl) {
      // Anchor at the top of the latest turn so long refutations start in view.
      container.scrollTo({
        top: Math.max(0, latestTurnEl.offsetTop - 8),
        behavior: "smooth",
      });
    }
  }, [activeThreadKey, activeTurnsCount, isSubmitting]);

  if (!activeThread) {
    return (
      <div className="shrink-0 border-t border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3.5 py-2.5">
        <div className="flex items-center gap-2 text-[11px] text-[var(--text-muted)]">
          <FlaskConical className="h-3.5 w-3.5 shrink-0 text-violet-400" />
          <span>
            Click a piece and its destination, or drag the piece, to ask{" "}
            <strong className="font-medium text-[var(--text-secondary)]">
              What-If
            </strong>
            .
          </span>
        </div>
      </div>
    );
  }

  const latest = activeThread.latestResponse;
  const labelMeta = latest ? MOVE_LABEL_META[latest.label] : null;
  const canSubmit =
    hasActiveGame && !isSubmitting && activeThread.draftQuestion.trim().length > 0;

  return (
    <div className="flex shrink-0 flex-col border-t-2 border-violet-500/45 bg-surface">
      {/* Header: Testing What-If: [Move SAN] */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-line bg-violet-100 px-3 py-2 dark:bg-violet-500/12">
        <div className="flex min-w-0 items-center gap-1.5">
          <FlaskConical className="h-3.5 w-3.5 shrink-0 text-violet-800 dark:text-violet-400" />
          <span className="truncate text-xs font-semibold text-violet-900 dark:text-violet-200">
            Testing What-If:{" "}
            <span className="font-mono text-[var(--text-primary)]">
              {activeThread.candidateMoveSan}
            </span>
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {latest && (
            <div className="flex items-center rounded border border-violet-400 bg-[var(--bg-panel)]/90 p-0.5 text-[10px] dark:border-violet-500/30">
              <button
                type="button"
                onClick={() => onChangeViewBoardState("after")}
                className={`rounded px-1.5 py-0.5 font-medium transition ${
                  viewBoardState === "after"
                    ? "bg-rose-100 text-rose-900 dark:bg-rose-500/25 dark:text-rose-300"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                }`}
                title="Show board after your What-If move with red refutation arrows"
              >
                After
              </button>
              <button
                type="button"
                onClick={() => onChangeViewBoardState("before")}
                className={`rounded px-1.5 py-0.5 font-medium transition ${
                  viewBoardState === "before"
                    ? "bg-emerald-100 text-emerald-900 dark:bg-emerald-500/25 dark:text-emerald-300"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                }`}
                title="Show board before your What-If move with green best-move arrow"
              >
                Before
              </button>
            </div>
          )}
          <button
            type="button"
            onClick={onCloseWhatIf}
            className="inline-flex h-6 w-6 items-center justify-center rounded border border-[var(--border-subtle)] bg-[var(--bg-panel)]/70 text-[var(--text-muted)] transition hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            title="Exit What-If and return to game position"
            aria-label="Exit What-If"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Eval Swing Summary (when Stockfish refutation completed) */}
      {latest && labelMeta && (
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-1.5 text-[11px]">
          <div className="flex items-center gap-1.5">
            <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${labelMeta.badgeClass}`}>
              {labelMeta.symbol ? `${labelMeta.symbol} ${labelMeta.shortName}` : labelMeta.shortName}
            </span>
            <span className="tabular-nums text-[var(--text-secondary)]">
              {formatWinPct(latest.win_pct_before)} → {formatWinPct(latest.win_pct_after)}
              {latest.win_pct_drop > 0 ? (
                <span className="ml-1 font-semibold text-rose-700 dark:text-rose-400">
                  (-{latest.win_pct_drop.toFixed(1)}%)
                </span>
              ) : null}
            </span>
          </div>
          <span className="text-[var(--text-muted)]">
            Best:{" "}
            <strong className="font-mono text-emerald-800 dark:text-emerald-400">
              {latest.best_move_san}
            </strong>
          </span>
        </div>
      )}

      {/* Multi-turn Thread History */}
      {(activeThread.turns.length > 0 || isSubmitting || activeThread.error) && (
        <div
          ref={scrollContainerRef}
          className="relative max-h-[min(26dvh,18rem)] space-y-2.5 overflow-y-auto overscroll-contain p-3"
        >
          {activeThread.turns.map((turn, turnIdx) => {
            const sourceKey = `whatif-${activeThread.key}-${turnIdx}`;
            const isLatestTurn = turnIdx === activeThread.turns.length - 1;
            return (
              <div
                key={turn.id}
                ref={isLatestTurn ? latestTurnRef : undefined}
                className="space-y-2"
              >
                {/* User question bubble */}
                <div className="ml-4 rounded-lg border border-violet-500/30 bg-violet-500/12 px-2.5 py-1.5 text-xs text-[var(--text-primary)]">
                  {turn.question}
                </div>

                {/* Grounded assistant refutation */}
                <div className="mr-1 space-y-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-2.5">
                  <VerificationBadge explanation={turn.response.explanation} />
                  <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
                    {turn.response.answer}
                  </p>
                  <CitedVariationList
                    variations={turn.response.explanation.cited_variations}
                    sourceKey={sourceKey}
                    variationPlayback={variationPlayback}
                    onSelectVariationMove={(variation, varIdx, stepIdx) =>
                      onSelectVariationMove(
                        activeThread,
                        turn.response,
                        variation,
                        varIdx,
                        stepIdx,
                      )
                    }
                  />
                </div>
              </div>
            );
          })}

          {isSubmitting && (
            <div className="flex items-center gap-2 rounded-lg border border-violet-400 bg-violet-100 px-3 py-2 text-xs text-violet-900 dark:border-violet-500/30 dark:bg-violet-500/10 dark:text-violet-200">
              <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0 text-violet-700 dark:text-violet-400" />
              <span>Running Stockfish 19 refutation &amp; grounded coach...</span>
            </div>
          )}

          {activeThread.error && (
            <div className="rounded-lg border border-rose-400 bg-rose-100 px-3 py-2 text-[11px] text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-300">
              {activeThread.error}
            </div>
          )}
        </div>
      )}

      {/* Prompt Composer */}
      <form
        className="shrink-0 space-y-2 border-t border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-2.5"
        onSubmit={(e) => {
          e.preventDefault();
          if (canSubmit) onSubmit();
        }}
      >
        {!hasActiveGame ? (
          <div className="flex items-center justify-between gap-2 text-[11px] text-amber-800 dark:text-amber-300">
            <span>Select or import a game to evaluate What-If moves.</span>
            <button
              type="button"
              onClick={onCloseWhatIf}
              className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[10px] font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]"
            >
              <RotateCcw className="h-3 w-3" />
              Reset
            </button>
          </div>
        ) : (
          <div className="flex items-end gap-2">
            <textarea
              rows={2}
              value={activeThread.draftQuestion}
              onChange={(e) => onDraftChange(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  if (canSubmit) onSubmit();
                }
              }}
              placeholder={
                activeThread.turns.length > 0
                  ? `Ask a follow-up about ${activeThread.candidateMoveSan}...`
                  : `Why couldn't I play ${activeThread.candidateMoveSan} here?`
              }
              className="min-w-0 flex-1 resize-none rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-2.5 py-1.5 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-violet-400 focus:outline-none"
              name="whatIfQuestion"
              aria-label="What-If question"
            />
            <button
              type="submit"
              disabled={!canSubmit}
              className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg bg-violet-500 px-3 text-xs font-semibold text-white transition hover:bg-violet-400 disabled:opacity-45"
            >
              {isSubmitting ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Send className="h-3.5 w-3.5" />
              )}
              Ask
            </button>
          </div>
        )}
      </form>
    </div>
  );
}
