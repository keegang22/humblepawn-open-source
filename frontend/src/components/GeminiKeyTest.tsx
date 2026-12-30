import { useState } from "react";
import { testGeminiKey } from "../api/client";
import type { GeminiKeyTier, UsageCostBreakdown } from "../types/api";

interface Props {
  /** The guest's key from this tab. Empty when the encrypted account key is used. */
  guestKey: string;
  onSpendUsage: (usage?: UsageCostBreakdown | null) => void;
}

const TONES: Record<GeminiKeyTier["tier"], string> = {
  paid: "border-emerald-400 bg-emerald-100 text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300",
  free: "border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300",
  unknown: "border-slate-400 bg-slate-100 text-slate-900 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100",
};

/** Ask which tier the connected Gemini key has. The result belongs to the key that was tested. */
export function GeminiKeyTest({ guestKey, onSpendUsage }: Props) {
  const [result, setResult] = useState<GeminiKeyTier | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run() {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const tier = await testGeminiKey({
        "X-BYOK-Provider": "gemini",
        ...(guestKey ? { "X-BYOK-API-Key": guestKey } : {}),
      });
      setResult(tier);
      onSpendUsage(tier.usage);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The key could not be tested.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-2 space-y-1.5 text-[11px]">
      <button
        type="button"
        onClick={() => void run()}
        disabled={busy}
        className="min-h-6 font-semibold text-sky-800 underline disabled:opacity-60 dark:text-sky-400"
      >
        {busy ? "Testing key…" : "Test free or paid tier (one very small paid request)"}
      </button>
      {result && <p role="status" className={`rounded-md border p-2 ${TONES[result.tier]}`}>{result.detail}</p>}
      {error && <p role="alert" className="text-red-700 dark:text-rose-400">{error}</p>}
    </div>
  );
}
