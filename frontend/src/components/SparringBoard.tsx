import { useEffect, useState } from "react";
import { fetchCoaches, fetchCurrentMatch } from "../api/client";
import { LiveMatch } from "../sparring/LiveMatch";
import { MatchSetup } from "../sparring/MatchSetup";
import type { CoachRegistryEntry, MatchRevision, SavedMatch, Side } from "../types/api";

interface SparringBoardProps {
  defaultElo: number;
  visible: boolean;
  onAnalyzeFinishedGame: (pgn: string, userColor: Side, match: MatchRevision) => Promise<void>;
}

export function SparringBoard({ defaultElo, visible, onAnalyzeFinishedGame }: SparringBoardProps) {
  const [coaches, setCoaches] = useState<CoachRegistryEntry[]>([]);
  const [match, setMatch] = useState<SavedMatch | null>(null);
  const [inMatch, setInMatch] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [attempt, retry] = useState(0);

  useEffect(() => {
    if (!visible || inMatch) return;
    const controller = new AbortController();
    const { signal } = controller;
    setLoading(true);
    setError(null);
    Promise.all([fetchCoaches(signal), fetchCurrentMatch(signal)])
      .then(([entries, saved]) => {
        if (signal.aborted) return;
        const active = entries.filter(entry => entry.status === "active");
        if (!active.length) throw new Error("No opponents are available.");
        setCoaches(active);
        setMatch(saved);
      })
      .catch((problem: unknown) => {
        if (!signal.aborted) setError(problem instanceof Error ? problem.message : "Could not open match settings.");
      })
      .finally(() => { if (!signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [visible, inMatch, attempt]);

  if (loading || error) {
    return (
      <div className="m-auto space-y-3 p-6 text-center text-sm" role={error ? "alert" : "status"}>
        <p>{error ?? "Loading opponents and saved board…"}</p>
        {error && (
          <button type="button" className="font-semibold underline" onClick={() => retry(value => value + 1)}>
            Try again
          </button>
        )}
      </div>
    );
  }

  const coach = coaches.find(entry => entry.id === match?.settings.coach_id);
  if (inMatch && match && coach) {
    return (
      <LiveMatch
        key={match.session_id}
        {...{ visible, defaultElo, coach, match, onAnalyzeFinishedGame }}
        updateMatch={setMatch}
        openMenu={() => setInMatch(false)}
      />
    );
  }

  return (
    <MatchSetup
      coaches={coaches}
      saved={match}
      defaultElo={defaultElo}
      playMatch={saved => {
        setMatch(saved);
        setInMatch(true);
      }}
    />
  );
}
