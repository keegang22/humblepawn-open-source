/** Runtime validators and metadata extractor for v1 legacy backups, v2 wrapped backups, and raw ChessHistoryArchive files. */
import type { ChessHistoryArchive } from "../types/api";
import type {
  CoachCacheEntry, FSRSDrillCard, GameAnalysisRecord, GameRecord, LeakSnapshot, SyncMetaRecord,
} from "./schema";

export interface LegacyBackup {
  schemaVersion: 1;
  exportedAt: string;
  deviceId: string;
  gameCount: number;
  tables: {
    games: GameRecord[];
    analyses: GameAnalysisRecord[];
    coachCache: CoachCacheEntry[];
    drillCards: FSRSDrillCard[];
    leakSnapshots: LeakSnapshot[];
    syncMeta: SyncMetaRecord[];
  };
}

export interface HistoryBackup {
  schemaVersion: 2;
  exportedAt: string;
  deviceId: string;
  gameCount: number;
  history: ChessHistoryArchive;
}

export type HistoryFile = HistoryBackup | LegacyBackup | ChessHistoryArchive;

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function rows(value: unknown): value is Record<string, unknown>[] {
  return Array.isArray(value) && value.every(record);
}

function timestamp(value: unknown): value is string {
  return typeof value === "string" && Number.isFinite(Date.parse(value));
}

function history(value: unknown): value is ChessHistoryArchive {
  return record(value) && value.version === 1 && timestamp(value.archived_at)
    && typeof value.user_id === "string" && typeof value.username === "string"
    && rows(value.games) && value.games.every(game =>
      typeof game.game_id === "string" && typeof game.pgn === "string"
      // Exclude demo seeds and temporary pasted PGNs from portable history archives.
      && !game.is_seed && !game.is_ephemeral)
    && rows(value.analysis) && rows(value.moments) && rows(value.drills)
    && record(value.stats) && Number.isInteger(value.stats.total_games_analyzed);
}

function backup(value: unknown): value is HistoryBackup | LegacyBackup {
  if (!record(value) || !timestamp(value.exportedAt) || typeof value.deviceId !== "string") return false;
  if (value.schemaVersion === 2) return history(value.history) && value.gameCount === value.history.games.length;
  const data = value.tables;
  return value.schemaVersion === 1 && record(data) && rows(data.games) && value.gameCount === data.games.length
    && data.games.every(game => typeof game.gameUid === "string" && typeof game.pgn === "string")
    && rows(data.analyses) && rows(data.coachCache) && rows(data.drillCards)
    && rows(data.leakSnapshots) && rows(data.syncMeta);
}

export function readHistoryFile(value: unknown): HistoryFile {
  if (history(value) || backup(value)) return value;
  throw new Error("This file is incomplete or uses an unsupported chess history format.");
}

/** Imported copies remain separate from authoritative games, stats and review scheduling. */
export function describeHistory(file: HistoryFile) {
  if ("schemaVersion" in file && file.schemaVersion === 1) {
    return {
      name: "Legacy backup", date: file.exportedAt, games: file.tables.games,
      analyses: file.tables.analyses.length, drills: file.tables.drillCards.length,
    };
  }
  const data = "schemaVersion" in file ? file.history : file;
  return {
    name: data.username, date: data.archived_at, games: data.games,
    analyses: data.analysis.length, drills: data.drills.length,
  };
}
