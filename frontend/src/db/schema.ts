/** Dexie schema for LocalChessCoachDB (browser-side games, analyses, coach cache, drills, sync metadata, and encrypted vault). */
import Dexie, { type EntityTable } from 'dexie';

export interface GameRecord {
  gameUid: string;
  source: string;
  externalId?: string;
  pgn: string;
  white: string;
  black: string;
  userColor?: 'white' | 'black' | null;
  result?: string;
  timeControl?: string | null;
  eco?: string | null;
  openingName?: string | null;
  playedAt: string;
  createdAt: string;
}

export interface GameAnalysisRecord {
  gameUid: string;
  analyzedAt: string;
  engineVersion: string;
  gameAccuracy: number | null;
  whiteAccuracy: number | null;
  blackAccuracy: number | null;
  winPctsJson: string;
  plySummariesJson: string;
}

export interface CoachCacheEntry {
  cacheKey: string;
  fenHash: string;
  model: string;
  explanationJson: string;
  createdAt: string;
}

export interface FSRSDrillCard {
  cardId: string;
  gameUid: string;
  ply: number;
  fen: string;
  bestUci: string;
  primaryMotif?: string | null;
  state: 'new' | 'learning' | 'review' | 'relearning';
  dueAt: string;
  lastReviewAt?: string | null;
  timesPassed: number;
  timesFailed: number;
}

export interface LeakSnapshot {
  id?: number;
  computedAt: string;
  totalGamesAnalyzed: number;
  payloadJson: string;
}

export interface SyncMetaRecord {
  key: string;
  value: string;
  updatedAt: string;
}

import type { Maia3TierId } from '../engines/manifest';

export interface EncryptedVaultRecord {
  id: string;
  provider: 'gemini' | 'openai' | 'cloud';
  saltB64: string;
  ivB64: string;
  ciphertextB64: string;
  updatedAt: string;
}

/** Per-device cached client-side Maia-3 calibration for non-ephemeral analyzed games. */
export interface MaiaCalibrationRecord {
  cacheKey: string;
  gameId: string;
  ply: number;
  userElo: number;
  tierId: Maia3TierId;
  provider: 'webgpu' | 'wasm';
  maiaBestMoveUci: string | null;
  maiaBestMoveSan: string | null;
  practicalTrapScore: number | null;
  humanBestMoveUci: string | null;
  humanBestMoveSan: string | null;
  humanBestMoveProb: number | null;
  bestMoveHumanProb: number | null;
  updatedAt: string;
}

export class ChessCoachDB extends Dexie {
  games!: EntityTable<GameRecord, 'gameUid'>;
  analyses!: EntityTable<GameAnalysisRecord, 'gameUid'>;
  coachCache!: EntityTable<CoachCacheEntry, 'cacheKey'>;
  drillCards!: EntityTable<FSRSDrillCard, 'cardId'>;
  leakSnapshots!: EntityTable<LeakSnapshot, 'id'>;
  syncMeta!: EntityTable<SyncMetaRecord, 'key'>;
  keyVault!: EntityTable<EncryptedVaultRecord, 'id'>;
  maiaCalibrations!: EntityTable<MaiaCalibrationRecord, 'cacheKey'>;

  constructor() {
    super('LocalChessCoachDB');
    this.version(1).stores({
      games: 'gameUid, source, playedAt, userColor, eco, [source+externalId]',
      analyses: 'gameUid, analyzedAt, engineVersion, gameAccuracy',
      coachCache: 'cacheKey, fenHash, createdAt',
      drillCards: 'cardId, gameUid, dueAt, state, primaryMotif',
      leakSnapshots: '++id, computedAt',
      syncMeta: 'key',
      keyVault: 'id',
    });
    this.version(2).stores({
      games: 'gameUid, source, playedAt, userColor, eco, [source+externalId]',
      analyses: 'gameUid, analyzedAt, engineVersion, gameAccuracy',
      coachCache: 'cacheKey, fenHash, createdAt',
      drillCards: 'cardId, gameUid, dueAt, state, primaryMotif',
      leakSnapshots: '++id, computedAt',
      syncMeta: 'key',
      keyVault: 'id',
      maiaCalibrations: 'cacheKey, gameId, tierId, userElo, updatedAt',
    });
  }
}

export const db = new ChessCoachDB();
