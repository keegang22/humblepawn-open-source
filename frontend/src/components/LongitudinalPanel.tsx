/** Displays opportunity-normalized longitudinal concept tracking for signed-in users. */
import { useEffect, useState } from "react";
import { ShieldCheck } from "lucide-react";
import { fetchPlayerModel } from "../api/client";
import type { PlayerModelResponse } from "../types/api";

function formatConcept(conceptId: string): string {
  return conceptId.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

function formatSuppression(reason: string | null): string {
  if (!reason) return "Insufficient data";
  if (reason.startsWith("INSUFFICIENT_OPPORTUNITIES:")) {
    return `Need more opportunities (${reason.split(":")[1]})`;
  }
  if (reason.startsWith("INSUFFICIENT_DISTINCT_GAMES:")) {
    return `Need more games (${reason.split(":")[1]})`;
  }
  if (reason === "BELOW_WEAKNESS_THRESHOLD") return "Below threshold";
  if (reason === "NO_OPPORTUNITIES_RECORDED") return "No opportunities yet";
  return reason;
}

function pct(value: number | null): string {
  return value === null ? "—" : `${(value * 100).toFixed(1)}%`;
}

export function LongitudinalPanel({
  visible,
  refreshKey,
  onOpenSettings,
}: {
  visible: boolean;
  refreshKey: number;
  onOpenSettings: () => void;
}) {
  const [data, setData] = useState<PlayerModelResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [changeTick, setChangeTick] = useState(0);

  useEffect(() => {
    const onChange = () => setChangeTick((v) => v + 1);
    window.addEventListener("humblepawn:player-model-changed", onChange);
    return () => window.removeEventListener("humblepawn:player-model-changed", onChange);
  }, []);

  useEffect(() => {
    if (!visible) return;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    void fetchPlayerModel(controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setData(res);
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Could not load longitudinal tracking.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [visible, refreshKey, changeTick]);

  return (
    <section className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-sky-700 dark:text-sky-400" />
          <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
            Longitudinal Pattern Tracking
          </h2>
        </div>
        {data && (
          <span
            className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
              data.longitudinal_consent
                ? "bg-emerald-100 text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300"
                : "bg-slate-200 text-slate-800 dark:bg-slate-700 dark:text-slate-200"
            }`}
          >
            {data.longitudinal_consent ? "Opt-in enabled" : "Off"}
          </span>
        )}
      </div>

      {error ? (
        <p role="alert" className="mt-2 text-xs text-rose-800 dark:text-rose-300">
          {error}
        </p>
      ) : loading || !data ? (
        <p role="status" className="mt-2 text-xs text-[var(--text-secondary)]">
          Loading longitudinal stats…
        </p>
      ) : !data.longitudinal_consent ? (
        <div className="mt-2 flex flex-wrap items-center justify-between gap-3">
          <p className="max-w-2xl text-xs leading-relaxed text-[var(--text-secondary)]">
            Strictly opt-in and off by default. Enable it in Settings → Account
            &amp; Security to track opportunity-normalized error rates and 95%
            Wilson confidence intervals across your own saved games (excluding
            pasted PGNs and demo games).
          </p>
          <button
            type="button"
            onClick={onOpenSettings}
            className="shrink-0 rounded-lg border border-[var(--border-strong)] px-3 py-1.5 text-xs font-semibold hover:bg-[var(--bg-hover)]"
          >
            Open Settings
          </button>
        </div>
      ) : data.concepts.length === 0 ? (
        <p className="mt-2 text-xs leading-relaxed text-[var(--text-secondary)]">
          No tracked opportunities yet. Analyze a saved game with your color set
          to measure your own decisions. Pasted PGNs and demo games stay
          excluded.
        </p>
      ) : (
        <div className="mt-3 overflow-x-auto">
          <table className="w-full min-w-[34rem] border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-[var(--border-subtle)] text-[var(--text-secondary)]">
                <th className="py-2 pr-3 font-medium">Concept</th>
                <th className="px-2 py-2 font-medium">Errors / Opps</th>
                <th className="px-2 py-2 font-medium">Rate</th>
                <th className="px-2 py-2 font-medium">95% Wilson CI</th>
                <th className="px-2 py-2 font-medium">Games</th>
                <th className="py-2 pl-2 font-medium">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {data.concepts.map((row) => (
                <tr key={row.concept_id}>
                  <td className="py-2 pr-3 font-medium text-slate-900 dark:text-slate-100">
                    {formatConcept(row.concept_id)}
                  </td>
                  <td className="px-2 py-2 tabular-nums">
                    {row.errors} / {row.opportunities}
                  </td>
                  <td className="px-2 py-2 tabular-nums">
                    {pct(row.conditional_error_rate)}
                  </td>
                  <td className="px-2 py-2 tabular-nums">
                    {row.wilson_ci_95
                      ? `${pct(row.wilson_ci_95[0])} – ${pct(row.wilson_ci_95[1])}`
                      : "—"}
                  </td>
                  <td className="px-2 py-2 tabular-nums">{row.distinct_games}</td>
                  <td className="py-2 pl-2">
                    {row.weakness_declared ? (
                      <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
                        Weakness
                      </span>
                    ) : (
                      <span className="text-[var(--text-secondary)]">
                        {formatSuppression(row.suppression_reason)}
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {data.due_reviews.length > 0 && (
            <p className="mt-2 text-[11px] text-[var(--text-secondary)]">
              {data.due_reviews.length} longitudinal review
              {data.due_reviews.length === 1 ? "" : "s"} currently due.
            </p>
          )}
        </div>
      )}
    </section>
  );
}
