/** Leak analytics cards: Bayesian recurring mistakes, rolling progress trends, opening/motif/phase/clock bar breakdowns. */
import { useState } from "react";
import { Target, Activity, Clock, Layers, TrendingDown, TrendingUp } from "lucide-react";
import type { LeakBucketStat, LeaksAnalyticsResponse, LeakTrend } from "../types/api";

function formatLabel(raw: string): string {
  return raw
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function clockBucketLabel(key: string): string {
  if (key === "low") return "Low Clock (<60s)";
  if (key === "normal") return "Normal Clock (>=60s)";
  return "No Clock Data";
}

function trendBadge(trend: LeakTrend): {
  label: string;
  classes: string;
  Icon: typeof TrendingDown;
} {
  if (trend === "improving") {
    return {
      label: "Improving",
      classes:
        "bg-emerald-100 text-emerald-900 border-emerald-400 dark:bg-emerald-500/15 dark:text-emerald-400 dark:border-emerald-500/30",
      Icon: TrendingDown,
    };
  }
  if (trend === "worsening") {
    return {
      label: "Worsening",
      classes:
        "bg-rose-100 text-rose-900 border-rose-400 dark:bg-rose-500/15 dark:text-rose-400 dark:border-rose-500/30",
      Icon: TrendingUp,
    };
  }
  if (trend === "stable") {
    return {
      label: "Flat",
      classes:
        "bg-amber-100 text-amber-900 border-amber-400 dark:bg-amber-500/15 dark:text-amber-400 dark:border-amber-500/30",
      Icon: Activity,
    };
  }
  return {
    label: "Needs earlier games",
    classes:
      "bg-slate-200 text-slate-700 border-slate-400 dark:bg-slate-500/15 dark:text-slate-400 dark:border-[var(--border-subtle)]",
    Icon: Activity,
  };
}

function HorizontalBars({
  items,
  labelFormatter = formatLabel,
  barColorClass = "bg-sky-500",
  emptyText = "No data yet.",
}: {
  items: LeakBucketStat[];
  labelFormatter?: (key: string) => string;
  barColorClass?: string;
  emptyText?: string;
}) {
  if (items.length === 0) {
    return (
      <div className="py-6 text-center text-xs text-[var(--text-secondary)]">
        {emptyText}
      </div>
    );
  }
  // EPSILON floor avoids 0/0 NaN bar widths when every bucket has zero loss.
  const maxLoss = Math.max(...items.map((i) => i.total_win_pct_lost), Number.EPSILON);

  return (
    <div className="space-y-3">
      {items.slice(0, 8).map((item) => {
        const pct = (item.total_win_pct_lost / maxLoss) * 100;
        return (
          <div key={item.key} className="space-y-1">
            <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1 text-xs">
              <span className="min-w-0 font-medium wrap-anywhere text-[var(--text-primary)]">
                {labelFormatter(item.key)}
              </span>
              <span className="shrink-0 tabular-nums text-[var(--text-secondary)]">
                {item.total_win_pct_lost.toFixed(1)} pp lost · {item.occurrences}{" "}
                {item.occurrences === 1 ? "mistake" : "mistakes"}
              </span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
              <div
                className={`h-full rounded-full transition-all ${barColorClass}`}
                style={{ width: `${pct}%` }}
              />
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function Breakdowns({ analytics }: { analytics: LeaksAnalyticsResponse }) {
  const [openingFilter, setOpeningFilter] = useState<"all" | "white" | "black">("all");
  const filteredOpenings = analytics.opening_leaks.filter(item => openingFilter === "all" || item.side === openingFilter);
  return (
    <>
      <div className="min-w-0 space-y-4 lg:col-span-5">
        {analytics.leak_posteriors.length > 0 && (
          <section className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4">
            <h2 className="text-base font-semibold">Recurring mistakes</h2>
            <p className="mt-1 text-xs leading-relaxed text-[var(--text-secondary)]">
              Each game counts once per category in a phase you reached. The order uses the 95% lower credible
              bound, so a single mistake carries less weight than a pattern across games.
            </p>
            <ul className="mt-3 divide-y divide-[var(--border-subtle)]">
              {analytics.leak_posteriors.slice(0, 6).map(item => (
                <li key={item.leak_key} className="flex flex-col gap-1 py-2 text-sm">
                  <div className="flex items-baseline justify-between gap-3">
                    <span className="min-w-0 font-semibold wrap-anywhere">{formatLabel(item.game_phase)} · {formatLabel(item.motif)}</span>
                    <span className="shrink-0 whitespace-nowrap text-xs tabular-nums">{item.error_games} of {item.error_games + item.success_games} games</span>
                  </div>
                  <span className="text-xs tabular-nums text-[var(--text-secondary)]">
                    Estimated rate {(100 * item.posterior_error_rate).toFixed(1)}% · Lower bound {(100 * item.lower_bound_95).toFixed(1)}%
                  </span>
                </li>
              ))}
            </ul>
          </section>
        )}
        {/* Did My Fix Hold? Trend Panel */}
        <section className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-base font-semibold text-[var(--text-primary)]">
                Recent progress
              </h2>
              <p className="text-xs text-[var(--text-secondary)]">
                Average winning chance lost per game in the last 20 games and earlier games.
              </p>
            </div>
          </div>

          {!analytics || analytics.top_leaks_rolling.length === 0 ? (
            <div className="py-6 text-center text-xs text-[var(--text-secondary)]">
              {"Analyze at least one game with critical moments to see leak trends."}
            </div>
          ) : (
            <div className="mt-3 space-y-2">
              {analytics.top_leaks_rolling.map((leak) => {
                const badge = trendBadge(leak.trend);
                const BadgeIcon = badge.Icon;
                return (
                  <div
                    key={leak.leak_key}
                    className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <div className="text-xs font-semibold text-[var(--text-primary)]">
                          {formatLabel(leak.game_phase)} · {formatLabel(leak.motif)}
                        </div>
                        <div className="mt-0.5 text-[11px] text-[var(--text-secondary)] tabular-nums">
                          {leak.total_win_pct_lost.toFixed(1)} pp total lost ({leak.total_occurrences}x)
                        </div>
                      </div>
                      <span
                        className={`inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${badge.classes}`}
                      >
                        <BadgeIcon className="h-3 w-3" />
                        {badge.label}
                      </span>
                    </div>

                    <div className="mt-3 grid grid-cols-2 gap-2 border-t border-[var(--border-subtle)] pt-3 text-xs tabular-nums">
                      <div>
                        <div className="text-[11px] text-[var(--text-secondary)]">
                          Last {leak.recent_games_count} games
                        </div>
                        <div className="font-semibold text-[var(--text-primary)]">
                          {leak.recent_avg_per_game.toFixed(2)} pp / game
                        </div>
                      </div>
                      <div>
                        <div className="text-[11px] text-[var(--text-secondary)]">
                          Earlier ({leak.earlier_games_count})
                        </div>
                        <div className="font-semibold text-[var(--text-primary)]">
                          {leak.earlier_games_count > 0
                            ? `${leak.earlier_avg_per_game.toFixed(2)} pp / game`
                            : "—"}
                        </div>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>

      {/* Breakdowns Grid */}
      <div className="grid min-w-0 gap-4 sm:col-span-full sm:grid-cols-2">
        {/* Opening mistakes */}
        <section className="min-w-0 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">
              Worst Opening Lines
            </h2>
            <div className="inline-flex rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] p-0.5 text-xs">
              {(["all", "white", "black"] as const).map((side) => (
                <button
                  key={side}
                  type="button"
                  aria-pressed={openingFilter === side}
                  onClick={() => setOpeningFilter(side)}
                  className={`min-h-8 rounded-md px-2.5 capitalize motion-safe:transition ${
                    openingFilter === side
                      ? "bg-sky-100 font-semibold text-sky-900 dark:bg-sky-500/20 dark:text-sky-400"
                      : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                  }`}
                >
                  {side}
                </button>
              ))}
            </div>
          </div>

          <div className="mt-4 space-y-3">
            {filteredOpenings.length === 0 ? (
              <div className="py-6 text-center text-xs text-[var(--text-secondary)]">
                {"No opening mistakes recorded for this filter."}
              </div>
            ) : (
              filteredOpenings.slice(0, 8).map((item, idx) => {
                const maxLoss = Math.max(
                  ...filteredOpenings.map((o) => o.total_win_pct_lost),
                  Number.EPSILON,
                );
                const pct = (item.total_win_pct_lost / maxLoss) * 100;
                return (
                  <div
                    key={`${item.eco ?? "none"}-${item.opening_name}-${item.side}-${idx}`}
                    className="space-y-1"
                  >
                    <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1 text-xs">
                      <div className="flex min-w-0 flex-wrap items-baseline gap-1.5">
                        {item.eco && (
                          <span className="shrink-0 rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 font-mono text-[11px] font-semibold text-sky-800 dark:text-sky-400">
                            {item.eco}
                          </span>
                        )}
                        <span className="min-w-0 font-medium wrap-anywhere text-[var(--text-primary)]">
                          {item.opening_name}
                        </span>
                        <span className="shrink-0 rounded border border-[var(--border-subtle)] px-1.5 py-0.2 text-[10px] uppercase text-[var(--text-secondary)]">
                          {item.side}
                        </span>
                      </div>
                      <span className="shrink-0 tabular-nums text-[var(--text-secondary)]">
                        {item.total_win_pct_lost.toFixed(1)}% · {item.occurrences}x
                      </span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
                      <div
                        className="h-full rounded-full bg-amber-500"
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </section>

        {/* Most Missed Tactical Motifs (Strict Tactical Allowlist) */}
        <section className="min-w-0 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4">
          <h2 className="mb-4 text-sm font-semibold text-[var(--text-primary)]">
            Most Missed Tactical Motifs
          </h2>
          <HorizontalBars
            items={analytics.by_motif ?? []}
            barColorClass="bg-rose-500"
            emptyText={
              "No tactical motifs recorded yet."
            }
          />
        </section>

        {/* Positional Weaknesses (Separate from Tactical Motifs) */}
        <section className="min-w-0 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4">
          <div className="mb-4 flex items-center gap-2">
            <Target className="h-4 w-4 text-amber-700 dark:text-amber-400" />
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">
              Positional Weaknesses
            </h2>
          </div>
          <HorizontalBars
            items={analytics.by_positional_weakness ?? []}
            barColorClass="bg-amber-500"
            emptyText={
              "No positional weaknesses recorded yet."
            }
          />
        </section>

        {/* Game Phase Breakdown */}
        <section className="min-w-0 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4">
          <div className="mb-4 flex items-center gap-2">
            <Layers className="h-4 w-4 text-sky-700 dark:text-sky-400" />
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">
              Mistakes by Game Phase
            </h2>
          </div>
          <HorizontalBars
            items={analytics.by_game_phase ?? []}
            barColorClass="bg-sky-600 dark:bg-sky-500"
            emptyText={
              "No game phase data yet."
            }
          />
        </section>
      </div>
      {/* Time Trouble vs Normal Clock */}
      <section className="col-span-full min-w-0 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4">
        <div className="mb-4 flex items-center gap-2">
          <Clock className="h-4 w-4 text-emerald-700 dark:text-emerald-400" />
          <h2 className="text-sm font-semibold text-[var(--text-primary)]">
            Time Trouble vs Normal Clock
          </h2>
        </div>
        <HorizontalBars
          items={analytics.by_clock_bucket ?? []}
          labelFormatter={clockBucketLabel}
          barColorClass="bg-emerald-500"
          emptyText={
            "No clock pressure data yet."
          }
        />
      </section>
    </>
  );
}
