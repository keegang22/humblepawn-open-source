/** Opt-in longitudinal player model consent and erasure controls for signed-in accounts. */
import { useEffect, useState } from "react";
import { Loader2, ShieldCheck, Trash2 } from "lucide-react";
import {
  erasePlayerModel,
  fetchPlayerModel,
  setPlayerModelConsent,
} from "../api/client";
import type { PlayerModelResponse } from "../types/api";

export function PlayerModelSettingsSection() {
  const [data, setData] = useState<PlayerModelResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    void fetchPlayerModel(controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setData(res);
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Could not load tracking settings.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, []);

  const enabled = Boolean(data?.longitudinal_consent);

  const handleToggle = async () => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const next = !enabled;
      const updated = await setPlayerModelConsent(next);
      setData(updated);
      window.dispatchEvent(new Event("humblepawn:player-model-changed"));
      setMessage(
        next
          ? "Longitudinal tracking enabled for newly analyzed saved games."
          : "Longitudinal tracking paused. No new opportunities will be recorded.",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update tracking preference.");
    } finally {
      setBusy(false);
    }
  };

  const handleErase = async () => {
    if (
      !window.confirm(
        "Permanently erase all longitudinal pattern records and consent settings from the active database?",
      )
    ) {
      return;
    }
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const result = await erasePlayerModel();
      setData((prev) => ({
        enabled: prev?.enabled ?? true,
        longitudinal_consent: false,
        concepts: [],
        due_reviews: [],
      }));
      window.dispatchEvent(new Event("humblepawn:player-model-changed"));
      setMessage(
        `Erased ${result.deleted_records} longitudinal record${result.deleted_records === 1 ? "" : "s"} and reset consent to off.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not erase longitudinal data.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-2.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-900 dark:text-slate-100">
          <ShieldCheck className="h-3.5 w-3.5 text-sky-700 dark:text-sky-400" />
          <span>Longitudinal Pattern Tracking (Opt-In)</span>
        </div>
        <span
          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
            enabled
              ? "bg-emerald-100 text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300"
              : "bg-slate-200 text-slate-800 dark:bg-slate-700 dark:text-slate-200"
          }`}
        >
          {loading ? "Loading…" : enabled ? "Enabled" : "Off (default)"}
        </span>
      </div>

      <p className="text-[11px] leading-relaxed text-slate-600 dark:text-slate-400">
        When enabled, HumblePawn records opportunity-normalized metrics for your
        own moves in newly analyzed saved games (starting with immediate
        mate-defense decisions). Pasted PGNs, demo/seed games, and guest
        sessions are excluded. Pausing stops new recording; erasing removes
        records from the active database. Account deletion also erases them.
      </p>

      <div className="flex flex-wrap items-center gap-2 pt-0.5">
        <button
          type="button"
          disabled={loading || busy || data === null}
          onClick={() => void handleToggle()}
          className="inline-flex items-center gap-1.5 rounded-lg bg-blue-700 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-blue-800 disabled:opacity-55 dark:bg-blue-600 dark:hover:bg-blue-500"
        >
          {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
          {enabled ? "Pause Tracking" : "Enable Tracking"}
        </button>
        <button
          type="button"
          disabled={loading || busy || data === null}
          onClick={() => void handleErase()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-rose-400 bg-[var(--bg-panel)] px-3 py-1.5 text-xs font-semibold text-rose-800 transition hover:bg-rose-50 disabled:opacity-55 dark:border-rose-500/50 dark:text-rose-300 dark:hover:bg-rose-500/15"
        >
          <Trash2 className="h-3.5 w-3.5" />
          Erase Longitudinal Data
        </button>
      </div>

      {message && (
        <div
          role="status"
          className="rounded-md border border-emerald-400 bg-emerald-100 px-2.5 py-1.5 text-xs text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300"
        >
          {message}
        </div>
      )}
      {error && (
        <div
          role="alert"
          className="rounded-md border border-rose-400 bg-rose-100 px-2.5 py-1.5 text-xs text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300"
        >
          {error}
        </div>
      )}
    </div>
  );
}
