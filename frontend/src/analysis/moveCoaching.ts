import type { CoachingExplanation, GameDetailResponse, PlySummary } from "../types/api";

type AnalyzedGame = Pick<GameDetailResponse, "game_id" | "analyzed_at" | "is_analyzed" | "plies">;

export interface MoveCoachingState {
  pending: boolean;
  error?: string;
  explanation?: CoachingExplanation;
}

export function getAnalyzedPly(game: AnalyzedGame | null, ply: number): PlySummary | null {
  if (!game?.is_analyzed || !game.analyzed_at || !Number.isInteger(ply) || ply < 1) return null;
  const move = game.plies[ply - 1];
  return move?.ply === ply ? move : null;
}

export function moveCoachingKey(game: AnalyzedGame | null, ply: number): string | null {
  if (!game || !getAnalyzedPly(game, ply)) return null;
  return JSON.stringify([game.game_id, game.analyzed_at, ply]);
}

export function coachingStateAt(
  states: Readonly<Record<string, MoveCoachingState>>,
  game: AnalyzedGame | null,
  ply: number,
): MoveCoachingState | undefined {
  const key = moveCoachingKey(game, ply);
  return key ? states[key] : undefined;
}
