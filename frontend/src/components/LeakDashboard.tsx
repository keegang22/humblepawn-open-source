import { BarChart3, Dumbbell } from "lucide-react";
import { ANALYSIS_NAV_LABEL, PUZZLES_NAV_LABEL, STATS_NAV_LABEL } from "../config/brand";
import { AccuracyChart } from "../stats/AccuracyChart";
import { Breakdowns } from "../stats/Breakdowns";
import { StatsControls } from "../stats/StatsControls";
import { UsageSummary } from "../stats/UsageSummary";
import { useStats, type StatsProps } from "../stats/useStats";
import type { LeaksAnalyticsResponse } from "../types/api";
import { LongitudinalPanel } from "./LongitudinalPanel";

function Summary({ data }: { data: LeaksAnalyticsResponse }) {
  const accuracy = data.overall_avg_accuracy;
  const items = [
    ["Analyzed games", data.total_games_analyzed],
    ["Average accuracy", accuracy === null ? "—" : `${accuracy.toFixed(1)}%`],
    ["Critical moments", data.total_critical_moments],
    ["Winning chance lost", `${data.total_win_pct_lost.toFixed(1)} pp`],
  ];
  return (
    <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
      {items.map(([label, value]) => (
        <div key={label} className="flex min-w-0 flex-col justify-between gap-1 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-3 sm:p-4">
          <dt className="text-xs font-medium text-[var(--text-secondary)]">{label}</dt>
          <dd className="text-xl font-semibold wrap-anywhere tabular-nums sm:text-2xl">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function LeakDashboard(props: StatsProps) {
  const stats = useStats(props);
  if (!props.visible) return null;
  const { analytics, loading, error, invalid } = stats;
  return (
    <div className="min-h-0 min-w-0 flex-1 overflow-y-auto">
      <div className="mx-auto max-w-7xl space-y-4 px-3 pt-4 pb-20 sm:px-5 lg:pb-6">
        <header className="flex flex-wrap items-center justify-between gap-3">
          <h1 className="flex items-center gap-2 text-xl font-semibold">
            <BarChart3 className="text-sky-700 dark:text-sky-400" />{STATS_NAV_LABEL}
          </h1>
          <button type="button" onClick={props.onGoToPuzzles}
            className="inline-flex min-h-10 items-center gap-2 rounded-lg border border-[var(--border-strong)] px-3 text-sm font-semibold hover:bg-[var(--bg-hover)]">
            <Dumbbell size={16} />Practice {PUZZLES_NAV_LABEL.toLowerCase()}
          </button>
        </header>
        <StatsControls stats={stats} openSettings={props.onOpenSettings} />
        {!invalid && (error ? <p role="alert" className="text-rose-800 dark:text-rose-300">{error}</p>
          : loading || !analytics ? <p role="status" className="py-6 text-center text-sm">Loading your stats…</p>
          : (
            <>
              {analytics.total_games_analyzed > 0 ? (
                <>
                  <Summary data={analytics} />
                  <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-12">
                    <AccuracyChart points={analytics.accuracy_history} openGame={props.onOpenGame} />
                    <Breakdowns analytics={analytics} />
                  </div>
                </>
              ) : (
                <section className="rounded-2xl border border-dashed border-[var(--border-strong)] bg-[var(--bg-panel)] px-5 py-8 text-center">
                  <h2 className="text-lg font-semibold">No analyzed games match these filters</h2>
                  <p className="mx-auto mt-2 max-w-md text-sm leading-relaxed text-[var(--text-secondary)]">
                    Adjust the filters, import a public game above, or analyze a game from your library.
                    Pasted games stay out of your stats.
                  </p>
                  <button type="button" className="mt-4 rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-800"
                    onClick={props.onBackToAnalysis}>Go to {ANALYSIS_NAV_LABEL}</button>
                </section>
              )}
              {props.isSignedIn && (
                <LongitudinalPanel
                  visible={props.visible}
                  refreshKey={analytics.total_games_analyzed}
                  onOpenSettings={props.onOpenSettings}
                />
              )}
              <UsageSummary usage={analytics.model_usage} />
            </>
          ))}
      </div>
    </div>
  );
}
