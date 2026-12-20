import { BarChart3, Dumbbell } from "lucide-react";
import { ANALYSIS_NAV_LABEL, PUZZLES_NAV_LABEL, STATS_NAV_LABEL } from "../config/brand";

interface PlaceholderTabProps {
  variant: "leaks" | "drills";
  onBackToReview: () => void;
}

export function PlaceholderTab({
  variant,
  onBackToReview,
}: PlaceholderTabProps) {
  const isLeaks = variant === "leaks";
  const Icon = isLeaks ? BarChart3 : Dumbbell;

  return (
    <div className="flex flex-1 items-center justify-center p-6">
      <div className="w-full max-w-lg rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-8 text-center shadow-lg">
        <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-xl bg-sky-100 text-sky-900 ring-1 ring-sky-400 dark:bg-sky-500/15 dark:text-sky-400 dark:ring-sky-500/30">
          <Icon className="h-6 w-6" />
        </div>
        <h2 className="text-xl font-semibold text-[var(--text-primary)]">
          {isLeaks ? STATS_NAV_LABEL : PUZZLES_NAV_LABEL}
        </h2>
        <p className="mt-2 text-sm text-[var(--text-muted)]">
          {isLeaks
            ? "Cross-game Win% analytics by phase, opening, tactical motif, and clock pressure will appear here."
            : "Spaced-repetition blunder puzzles (4h -> 1d -> 3d -> 1w -> 2w -> 1m) queued from analyzed games will appear here."}
        </p>
        <button
          type="button"
          onClick={onBackToReview}
          className="mt-6 rounded-lg bg-blue-700 px-4 py-2 text-xs font-semibold text-white transition hover:bg-blue-800 dark:bg-blue-600 dark:hover:bg-blue-500"
        >
          Back to {ANALYSIS_NAV_LABEL}
        </button>
      </div>
    </div>
  );
}
