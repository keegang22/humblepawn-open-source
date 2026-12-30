/** Optional restyle of a verified explanation in a coach's voice. The verified card above never changes. */
import { useState } from "react";
import { Loader2, MessageCircle } from "lucide-react";
import { fetchCoaches, requestCoachVoice } from "../api/client";
import type { CoachVoiceResponse, UsageCostBreakdown } from "../types/api";

interface Props {
  gameId: string;
  ply: number;
  byokHeaders: Record<string, string>;
  onSpendUsage: (usage?: UsageCostBreakdown | null) => void;
}

export function CoachVoice({ gameId, ply, byokHeaders, onSpendUsage }: Props) {
  const [result, setResult] = useState<(CoachVoiceResponse & { coach: string }) | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function restyle() {
    setBusy(true);
    setError(null);
    try {
      const coach = (await fetchCoaches()).find(entry => entry.is_ai_persona && entry.status === "active");
      if (!coach) throw new Error("No AI coach is available.");
      const reply = await requestCoachVoice(gameId, ply, coach.id, byokHeaders);
      onSpendUsage(reply.usage);
      setResult({ ...reply, coach: coach.name });
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "The coach could not restyle this explanation.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2">
      {result?.applied ? (
        <div className="rounded-lg border border-line-strong bg-[var(--bg-panel)] p-2.5">
          <p className="mb-1 text-[11px] font-semibold">
            In {result.coach}&apos;s voice <span className="rounded border border-current px-1 text-[10px]">AI</span>
          </p>
          <p className="whitespace-pre-line text-xs leading-relaxed text-[var(--text-secondary)]">{result.styled_text}</p>
        </div>
      ) : (
        <button type="button" onClick={() => void restyle()} disabled={busy}
          className="inline-flex min-h-9 w-full items-center justify-center gap-1.5 rounded-lg border border-line-strong bg-elevated px-3 text-xs font-semibold disabled:opacity-55">
          {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <MessageCircle className="h-3.5 w-3.5" />}
          Hear it in a coach&apos;s voice (uses your AI key)
        </button>
      )}
      {result && !result.applied && (
        <p role="status" className="text-[11px] text-ink-secondary">
          The rewrite changed a chess fact, so the verified wording above stands.
        </p>
      )}
      {error && <p role="alert" className="text-[11px] text-rose-900 dark:text-rose-300">{error}</p>}
    </div>
  );
}
