/** Per-move Stockfish evidence, shown inside the coaching card. It never calls a paid AI provider. */
import { useEffect, useRef, useState } from "react";
import { analyzeEngineMove } from "../api/client";
import type { WebsiteEngineAnalysis } from "../types/api";

const rankingMessages: Record<WebsiteEngineAnalysis["ranking_verdict"], string | null> = {
  UNAVAILABLE: null,
  UNRESOLVED: "The evidence did not establish a move preference.",
  PRACTICALLY_CLOSE: "The examined moves were practically close.",
  STABLE_SEARCH_PREFERENCE: "Repeated searches established a preference among the examined moves.",
  PROVEN_OUTCOME_DIFFERENCE: "Exact evidence established an outcome difference.",
};

interface Entry {
  pending: boolean;
  result?: WebsiteEngineAnalysis;
  error?: string;
}

export interface EngineEvidence extends Partial<Entry> {
  san: string;
  run: () => void;
}

export function useEngineEvidence(
  gameId: string | null,
  move: { ply: number; played_san: string } | undefined,
): EngineEvidence | null {
  const [entries, setEntries] = useState<Record<string, Entry>>({});
  const requests = useRef(new Map<string, AbortController>());
  useEffect(() => {
    const active = requests.current;
    return () => active.forEach((controller) => controller.abort());
  }, []);
  if (!gameId || !move) return null;

  const { ply, played_san: san } = move;
  const key = `${gameId}:${ply}`;
  const entry = entries[key];

  async function run() {
    if (!gameId || requests.current.has(key) || entry?.result) return;
    const controller = new AbortController();
    requests.current.set(key, controller);
    const settle = (next: Entry) => {
      if (!controller.signal.aborted) setEntries((previous) => ({ ...previous, [key]: next }));
    };
    settle({ pending: true });
    try {
      const result = await analyzeEngineMove(gameId, ply, controller.signal);
      if (result.game_id !== gameId || result.ply !== ply || result.played_san !== san) {
        throw new Error("The position changed. Reopen the game and try again.");
      }
      settle({ pending: false, result });
    } catch (failure) {
      settle({ pending: false, error: failure instanceof Error ? failure.message : "Engine analysis is temporarily unavailable." });
    } finally {
      requests.current.delete(key);
    }
  }

  return { ...entry, san, run: () => void run() };
}

export function EngineEvidenceDetails({ engine }: { engine: EngineEvidence }) {
  const { pending, result, error } = engine;
  if (!pending && !result && !error) return null;
  const ranking = result && rankingMessages[result.ranking_verdict];
  return (
    <div className="space-y-2 border-t border-line pt-3 text-sm">
      <h3 className="text-xs font-semibold text-ink">Engine check</h3>
      {pending && <p role="status" className="text-ink-secondary">Checking with Stockfish…</p>}
      {error && <p role="alert" className="break-words text-ink">{error}</p>}
      {result && (
        <div role="status" className="space-y-2 text-ink-secondary">
          {result.capabilities.stockfish === "UNAVAILABLE" && <p>Stockfish analysis is unavailable.</p>}
          {ranking && <p>{ranking}</p>}
          {result.sections.length === 0 && (
            <p>The engine check found no mate, check, pin or double-attack difference to report for this move.</p>
          )}
          {result.sections.map((section, index) => (
            <div key={`${section.section}-${index}`}>
              {section.heading && <h4 className="font-semibold text-ink">{section.heading}</h4>}
              <p className="break-words">{section.text}</p>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
