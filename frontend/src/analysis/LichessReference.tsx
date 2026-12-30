import { useState } from "react";
import { fetchPositionReference } from "../api/client";
import type { CloudLine, PositionReference, TablebaseOutcome } from "../types/api";

const OUTCOMES: Record<TablebaseOutcome, string> = {
  win: "Win",
  "cursed-win": "Win, but drawn by the 50-move rule",
  draw: "Draw",
  "blessed-loss": "Loss, but drawn by the 50-move rule",
  loss: "Loss",
  unclear: "Not settled",
};

function score(line: CloudLine): string {
  if (line.mate !== null) return `Mate in ${Math.abs(line.mate)} for ${line.mate > 0 ? "White" : "Black"}`;
  const pawns = (line.cp ?? 0) / 100;
  return `${pawns > 0 ? "+" : ""}${pawns.toFixed(2)}`;
}

/** Reference data for the shown position, fetched only when the player asks for it. */
export function LichessReference({ fen }: { fen: string }) {
  const [state, setState] = useState<
    { fen: string; data?: PositionReference; error?: string } | null
  >(null);
  // A result belongs to the position it was asked for.
  const current = state?.fen === fen ? state : null;
  const busy = current !== null && !current.data && !current.error;

  async function lookUp() {
    setState({ fen });
    try {
      const data = await fetchPositionReference(fen);
      setState({ fen, data });
    } catch (reason) {
      setState({ fen, error: reason instanceof Error ? reason.message : "Lichess could not be reached." });
    }
  }

  const cloud = current?.data?.cloud;
  const tablebase = current?.data?.tablebase;
  return (
    <section aria-label="Lichess reference" className="mx-3 my-3 space-y-2 rounded-xl border border-line bg-elevated p-3 text-xs text-ink">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Lichess reference</h2>
        <button type="button" onClick={() => void lookUp()} disabled={busy}
          className="min-h-8 rounded-lg border border-line-strong bg-surface px-3 font-semibold hover:bg-interactive disabled:opacity-55">
          {busy ? "Looking up…" : "Look up this position"}
        </button>
      </div>
      <p className="text-ink-secondary">
        Sends this position to Lichess. Shown for comparison only: your grades and coaching come from the engine on this site.
      </p>
      <div aria-live="polite" className="space-y-2">
        {current?.error && <p role="alert" className="text-red-700 dark:text-rose-400">{current.error}</p>}
        {cloud?.status === "found" && (
          <div>
            <h3 className="font-semibold">Cloud evaluation{cloud.depth ? ` · depth ${cloud.depth}` : ""}</h3>
            <ul className="mt-1 space-y-1">
              {cloud.lines.map((line) => (
                <li key={line.moves_san.join(" ")} className="flex gap-2">
                  <span className="shrink-0 font-semibold tabular-nums">{score(line)}</span>
                  <span className="min-w-0 break-words">{line.moves_san.join(" ")}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {cloud?.status === "not_found" && <p>Lichess has no stored evaluation for this position.</p>}
        {cloud?.status === "unavailable" && <p>The Lichess cloud evaluation is unavailable right now.</p>}
        {tablebase?.status === "found" && tablebase.outcome && (
          <div>
            <h3 className="font-semibold">Tablebase · {OUTCOMES[tablebase.outcome]} for the side to move</h3>
            <ul className="mt-1 space-y-1">
              {tablebase.moves.map((move) => (
                <li key={move.uci}><span className="font-semibold">{move.san}</span>: {OUTCOMES[move.outcome]}</li>
              ))}
            </ul>
          </div>
        )}
        {tablebase?.status === "unavailable" && <p>The Lichess tablebase is unavailable right now.</p>}
      </div>
    </section>
  );
}
