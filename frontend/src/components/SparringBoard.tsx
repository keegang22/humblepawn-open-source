import { useEffect, useState } from "react";
import { fetchCoaches, fetchCurrentMatch } from "../api/client";
import { LiveMatch } from "../sparring/LiveMatch";
import { PlayAILobby } from "./PlayAILobby";
import type { CoachRegistryEntry, MatchRevision, SavedMatch, Side, WalletKeysResponse, UsageCostBreakdown } from "../types/api";
import { getActiveProviderSpend, type ByokWalletState } from "../utils/byokWallet";

interface SparringBoardProps {
  defaultElo: number;
  visible: boolean;
  wallet: ByokWalletState;
  serverWalletKeys: WalletKeysResponse | null;
  byokHeaders: Record<string, string>;
  onSpendUsage: (usage?: UsageCostBreakdown | null) => void;
  onAnalyzeFinishedGame: (pgn: string, userColor: Side, match: MatchRevision) => Promise<void>;
}

export function SparringBoard({
  defaultElo, visible, wallet, serverWalletKeys, byokHeaders, onSpendUsage, onAnalyzeFinishedGame,
}: SparringBoardProps) {
  const connected = getActiveProviderSpend(wallet, serverWalletKeys).connected;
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
        if (!entries.some(entry => entry.status === "active")) throw new Error("No opponents are available.");
        setCoaches(entries);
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

  const coach = coaches.find(entry => entry.id === match?.settings.coach_id && entry.status === "active");
  if (inMatch && match && coach) {
    return (
      <LiveMatch
        key={match.session_id}
        {...{ visible, coach, match, byokHeaders, connected, onSpendUsage, onAnalyzeFinishedGame }}
        updateMatch={setMatch}
        openMenu={() => setInMatch(false)}
      />
    );
  }

  return (
    <PlayAILobby
      wallet={wallet}
      connected={connected}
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
