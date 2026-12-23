/** On-demand grounded coaching explanation panel for a completed puzzle attempt (may incur paid BYOK tokens). */
import { useState } from "react";
import { Loader2, Sparkles } from "lucide-react";
import { explainMove } from "../api/client";
import type { CoachingExplanation, DueDrillItem, UsageCostBreakdown } from "../types/api";

export interface ExplanationProps {
  byokHeaders?: Record<string, string>;
  onExplainComplete?: () => void;
  onSpendUsage?: (usage: UsageCostBreakdown | null | undefined) => void;
}

export function PuzzleExplanation({ drill, onExplainComplete, byokHeaders = {}, onSpendUsage, lock }: ExplanationProps & {
  drill: DueDrillItem;
  lock: (active: boolean) => void;
}) {
  const [explaining, setExplaining] = useState(false);
  const [explanation, setExplanation] = useState<CoachingExplanation | null>(null);
  const [explainError, setExplainError] = useState<string | null>(null);

  const handleExplainWhy = async () => {
    if (explaining || explanation) return;
    lock(true);
    setExplaining(true);
    setExplainError(null);
    try {
      const res = await explainMove(
        drill.game_id,
        drill.ply,
        {},
        byokHeaders,
      );
      onSpendUsage?.(res.usage);
      setExplanation(res.explanation);
      onExplainComplete?.();
    } catch (err) {
      setExplainError(
        err instanceof Error ? err.message : "Failed to generate explanation.",
      );
    } finally {
      setExplaining(false);
      lock(false);
    }
  };
  return (
    <>
      {!explanation && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-secondary)]">
          <button type="button" onClick={() => void handleExplainWhy()} disabled={explaining}
            className="inline-flex min-h-10 items-center gap-1.5 rounded-lg border border-sky-400 bg-sky-100 px-3 font-semibold text-sky-900 hover:bg-sky-200 disabled:opacity-60 dark:border-sky-500/40 dark:bg-sky-500/15 dark:text-sky-300">
            {explaining ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
            Explain Why
          </button>
          <span>Explains the original move. May use paid API tokens.</span>
        </div>
      )}
      {explainError && (
        <div role="alert" className="rounded-xl border border-rose-400 bg-rose-100 px-4 py-3 text-xs text-rose-900 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
          {explainError}
        </div>
      )}

      {explanation && (
        <div className="space-y-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4 text-sm wrap-anywhere sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-semibold text-slate-900 dark:text-slate-100">
                Grounded Coaching Explanation
              </span>
              <span className="rounded border border-sky-400 bg-sky-100 px-1 py-0.25 text-[9px] font-bold uppercase text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300">
                {explanation.explanation_outcome === "template_fallback" ? "Local" : "AI"}
              </span>
            </div>
            <span className="rounded-full bg-[var(--bg-elevated)] px-2 py-0.5 text-[11px] text-slate-600 dark:text-slate-400">
              {explanation.explanation_model}
            </span>
          </div>
          <div>
            <div className="font-semibold text-sky-800 dark:text-sky-400">Intent Read</div>
            <p className="mt-0.5 text-slate-700 dark:text-slate-300">
              {explanation.intent_read}
            </p>
          </div>
          <div>
            <div className="font-semibold text-rose-700 dark:text-rose-400">Concrete Punishment</div>
            <p className="mt-0.5 text-slate-700 dark:text-slate-300">
              {explanation.concrete_punishment}
            </p>
          </div>
          <div>
            <div className="font-semibold text-emerald-800 dark:text-emerald-400">Better Plan</div>
            <p className="mt-0.5 text-slate-700 dark:text-slate-300">
              {explanation.better_plan}
            </p>
          </div>
          <div className="rounded-lg border border-amber-300 bg-amber-50 p-2.5 dark:border-amber-500/30 dark:bg-amber-500/15">
            <div className="font-semibold text-amber-900 dark:text-amber-300">Checklist Question</div>
            <p className="mt-0.5 text-amber-900 dark:text-amber-200">
              {explanation.checklist_question}
            </p>
          </div>
        </div>
      )}
    </>
  );
}
