/**
 * Stockfish 19 position scoring in a Web Worker for servers that run no engine
 * (ENGINE_EXECUTION_MODE=client_wasm). The server checks every line before using it.
 */
import { Chess } from "chess.js";
import { loadEnginePreferences } from "../config/engines.ts";
import type { BrowserEvaluation } from "../types/api";
import { BrowserStockfishClient, type StockfishAnalysisLine } from "./stockfishClient.ts";

const ANALYSIS_DEPTH = 14;
const LINES = 4;
const PV_PLIES = 12;

export function toEvaluation(fen: string, lines: StockfishAnalysisLine[]): BrowserEvaluation | null {
  const usable = lines.filter(line => line.depth >= 1 && line.pv.length > 0 && (line.cp !== null || line.mate !== null));
  if (usable.length === 0) return null;
  return {
    fen,
    lines: usable.map((line, index) => ({
      multipv: index + 1,
      depth: line.depth,
      ...(line.mate !== null ? { mate: line.mate } : { cp: line.cp ?? 0 }),
      ...(line.wdl ? { wdl: line.wdl } : {}),
      pv: line.pv.slice(0, PV_PLIES),
    })),
  };
}

/** Every position of the main line, from the first to the last. */
export function gamePositions(pgn: string): string[] {
  const game = new Chess();
  game.loadPgn(pgn);
  const moves = game.history({ verbose: true });
  return moves.length ? [moves[0].before, ...moves.map(move => move.after)] : [game.fen()];
}

interface Options {
  signal?: AbortSignal;
  onProgress?: (completed: number, total: number) => void;
}

async function evaluate(fens: string[], { signal, onProgress }: Options): Promise<BrowserEvaluation[]> {
  const prefs = loadEnginePreferences();
  const engine = new BrowserStockfishClient();
  try {
    await engine.load({ tierChoice: prefs.stockfishTier, allowHeavyDownload: prefs.allowHeavyDownloads, signal });
    const found: BrowserEvaluation[] = [];
    for (const [index, fen] of fens.entries()) {
      // The server scores finished positions itself, and the engine has no move to report there.
      if (new Chess(fen).moves().length > 0) {
        const result = await engine.analyzeFen(fen, { depth: ANALYSIS_DEPTH, multipv: LINES, signal });
        const evaluation = toEvaluation(fen, result.lines);
        if (!evaluation) throw new Error("On-device Stockfish 19 returned no usable line.");
        found.push(evaluation);
      }
      onProgress?.(index + 1, fens.length);
    }
    return found;
  } finally {
    engine.terminate();
  }
}

export function evaluateGame(pgn: string, options: Options = {}): Promise<BrowserEvaluation[]> {
  return evaluate(gamePositions(pgn), options);
}

/** The positions before and after the player's move, for the take-back check. */
export function evaluateTurn(fen: string, moveUci: string): Promise<BrowserEvaluation[]> {
  const board = new Chess(fen);
  board.move({ from: moveUci.slice(0, 2), to: moveUci.slice(2, 4), promotion: moveUci[4] });
  return evaluate([fen, board.fen()], {});
}
