/** Client-side-only Play AI opponent move runner (Maia-3 ONNX or strength-limited Stockfish 19 WASM). */
import type { EnginePreferences, SparringEngineChoice } from "../config/engines";
import { buildHistoryFensFromMoves } from "../engines/browserEngineController";
import { getLazyMaia3Client } from "../engines/maia3Client";
import { BrowserStockfishClient } from "../engines/stockfishClient";
import type { CoachRegistryEntry } from "../types/api";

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
  engineChoice: SparringEngineChoice;
  fen: string;
  movesUci: string[];
  botElo: number;
  userElo: number;
  coach: CoachRegistryEntry;
  prefs: EnginePreferences;
  signal?: AbortSignal;
}): Promise<{ moveUci: string; source: SparringEngineChoice }> {
  const { engineChoice, fen, movesUci, botElo, userElo, coach, prefs, signal } = input;

  if (engineChoice === "maia3") {
    const client = getLazyMaia3Client();
    await client.load({
      tierChoice: prefs.maiaTier,
      allowHeavyDownload: prefs.allowHeavyDownloads,
      signal,
    });
    const historyFens = buildHistoryFensFromMoves(movesUci, fen, 8);
    const prediction = await client.predict({
      fen,
      historyFens,
      selfElo: botElo,
      oppoElo: userElo,
      multipv: 5,
      temperature: coach.engine_config.temperature,
      topP: coach.engine_config.top_p,
    });
    if (!prediction.chosenMove) {
      throw new Error("On-device Maia-3 did not return a legal move for this position.");
    }
    return { moveUci: prediction.chosenMove, source: "maia3" };
  }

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
