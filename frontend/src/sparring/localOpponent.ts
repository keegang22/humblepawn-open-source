/** Computes Play AI opponent moves in the browser with strength-limited Stockfish 19. */
import type { EnginePreferences } from "../config/engines";
import { BrowserStockfishClient } from "../engines/stockfishClient";
import type { SparringEngineChoice } from "../types/api";

let sparringStockfishClient: BrowserStockfishClient | null = null;

function getSparringStockfishClient(): BrowserStockfishClient {
  if (!sparringStockfishClient) {
    sparringStockfishClient = new BrowserStockfishClient();
  }
  return sparringStockfishClient;
}

export function disposeSparringStockfishClient(): void {
  if (sparringStockfishClient) {
    sparringStockfishClient.terminate();
    sparringStockfishClient = null;
  }
}

export async function computeLocalOpponentMove(input: {
  fen: string;
  botElo: number;
  prefs: EnginePreferences;
  signal?: AbortSignal;
}): Promise<{ moveUci: string; source: SparringEngineChoice }> {
  const { fen, botElo, prefs, signal } = input;

  const sf = getSparringStockfishClient();
  await sf.load({
    tierChoice: prefs.stockfishTier,
    allowHeavyDownload: prefs.allowHeavyDownloads,
    signal,
  });
  const bestMove = await sf.playLimitedMove(fen, botElo, {
    movetimeMs: 250,
    depth: 10,
    signal,
  });
  if (!bestMove) {
    throw new Error("On-device Stockfish 19 did not return a legal move for this position.");
  }
  return { moveUci: bestMove, source: "stockfish_local" };
}
