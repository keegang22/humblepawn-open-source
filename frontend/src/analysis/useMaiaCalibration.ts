/** Runs opt-in client-side Maia-3 over analyzed critical moments and persists results per device in IndexedDB (never for ephemeral PGNs). */
import { useEffect, useMemo, useRef, useState } from "react";
import type { EnginePreferences } from "../config/engines";
import { db } from "../db/schema";
import { isAbortError } from "../engines/browserEngineController";
import { getLazyMaia3Client } from "../engines/maia3Client";
import {
  applyCalibrationToMoment,
  buildCalibrationKey,
  collectBeforeQueryMoves,
  deriveClientMaiaCalibration,
  getRefutationQueryMove,
  hasMissingMaiaFields,
  type ClientMaiaCalibration,
} from "../engines/maia3Calibration";
import type { Maia3TierId } from "../engines/manifest";
import type {
  ClientMaiaCalibrationPayload,
  CriticalMomentRecord,
  GameDetailResponse,
} from "../types/api";
import type { ReplayedPosition } from "../utils/chessHelpers";
import { getAnalyzedPly } from "./moveCoaching";

export interface MaiaCalibrationProviders {
  getExplainPayload: (ply: number) => Promise<ClientMaiaCalibrationPayload | null>;
  getWhatIfPayload: (fenBefore: string) => Promise<ClientMaiaCalibrationPayload | null>;
}

interface MaiaCalibrationProgress {
  completed: number;
  total: number;
}

export interface MaiaCalibrationResult {
  status: "idle" | "loading" | "calibrating" | "ready" | "error";
  progress: MaiaCalibrationProgress | null;
  error: string | null;
  enrichMoment: (moment: CriticalMomentRecord | null) => {
    moment: CriticalMomentRecord | null;
    onDeviceSource: { tierId: Maia3TierId; provider: "webgpu" | "wasm" } | null;
  };
  providers: MaiaCalibrationProviders;
}

export function useMaiaCalibration(options: {
  activeGame: GameDetailResponse | null;
  timeline: ReplayedPosition[];
  userElo: number;
  enabled: boolean;
  requiresOptIn: boolean;
  prefs: EnginePreferences;
  tierId: Maia3TierId;
}): MaiaCalibrationResult {
  const { activeGame, timeline, userElo, enabled, requiresOptIn, prefs, tierId } = options;
  const [byKey, setByKey] = useState<Record<string, ClientMaiaCalibration>>({});
  const byKeyRef = useRef<Record<string, ClientMaiaCalibration>>({});
  const [status, setStatus] = useState<MaiaCalibrationResult["status"]>("idle");
  const [progress, setProgress] = useState<MaiaCalibrationProgress | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    byKeyRef.current = byKey;
  }, [byKey]);

  const gameId = activeGame?.is_analyzed ? activeGame.game_id : null;
  const isEphemeral = Boolean(activeGame?.is_ephemeral);

  // Load persisted per-device calibrations from IndexedDB (strictly skipped for ephemeral PGNs).
  useEffect(() => {
    if (!gameId || isEphemeral) return;
    let cancelled = false;
    void db.maiaCalibrations
      .where("gameId")
      .equals(gameId)
      .toArray()
      .then((records) => {
        if (cancelled || records.length === 0) return;
        setByKey((prev) => {
          const next = { ...prev };
          for (const rec of records) {
            next[rec.cacheKey] = rec;
          }
          return next;
        });
      })
      .catch(() => {
        // IndexedDB may be unavailable in restricted private browsing sessions.
      });
    return () => {
      cancelled = true;
    };
  }, [gameId, isEphemeral]);

  // Compute missing critical-moment calibrations using the shared browser Maia-3 worker.
  useEffect(() => {
    if (!activeGame || !activeGame.is_analyzed || !enabled || requiresOptIn) {
      setStatus("idle");
      setProgress(null);
      setError(null);
      return;
    }

    const targets = activeGame.critical_moments
      .filter((moment) => hasMissingMaiaFields(moment))
      .sort((a, b) => a.ply - b.ply);

    if (targets.length === 0) {
      setStatus("ready");
      setProgress(null);
      setError(null);
      return;
    }

    const controller = new AbortController();
    let cancelled = false;

    const run = async () => {
      setError(null);
      const cachedMap = new Map<string, ClientMaiaCalibration>();
      if (!isEphemeral) {
        try {
          const existing = await db.maiaCalibrations
            .where("gameId")
            .equals(activeGame.game_id)
            .toArray();
          for (const rec of existing) {
            cachedMap.set(rec.cacheKey, rec);
          }
        } catch {
          // Proceed in memory if IndexedDB read fails.
        }
      }
      if (cancelled || controller.signal.aborted) return;

      const missing = targets.filter((moment) => {
        const key = buildCalibrationKey(activeGame.game_id, moment, userElo, tierId);
        return !cachedMap.has(key) && !(key in byKeyRef.current);
      });

      if (cachedMap.size > 0) {
        setByKey((prev) => {
          const next = { ...prev };
          for (const [k, v] of cachedMap) next[k] = v;
          return next;
        });
      }

      if (missing.length === 0) {
        setStatus("ready");
        setProgress(null);
        return;
      }

      const client = getLazyMaia3Client();
      setStatus("loading");
      setProgress({ completed: 0, total: missing.length });

      await client.load({
        tierChoice: prefs.maiaTier,
        allowHeavyDownload: prefs.allowHeavyDownloads,
        signal: controller.signal,
      });
      if (cancelled || controller.signal.aborted) return;

      setStatus("calibrating");
      let done = 0;

      for (const moment of missing) {
        if (cancelled || controller.signal.aborted) return;
        const beforeEnd = Math.max(0, moment.ply);
        const beforeHistory = timeline
          .slice(Math.max(0, beforeEnd - 8), beforeEnd)
          .map((pos) => pos.fen);
        const queryBefore = collectBeforeQueryMoves(moment);
        const beforePrediction = await client.predict({
          fen: moment.fen_before,
          historyFens: beforeHistory,
          selfElo: userElo,
          oppoElo: userElo,
          multipv: 5,
          temperature: 0.0,
          topP: 1.0,
          queryMoves: queryBefore,
        });
        if (cancelled || controller.signal.aborted) return;

        const refUci = getRefutationQueryMove(moment);
        let afterPrediction = null;
        if (refUci) {
          const afterEnd = Math.min(timeline.length, moment.ply + 1);
          const afterHistory = timeline
            .slice(Math.max(0, afterEnd - 8), afterEnd)
            .map((pos) => pos.fen);
          afterPrediction = await client.predict({
            fen: moment.fen_after,
            historyFens: afterHistory,
            selfElo: userElo,
            oppoElo: userElo,
            multipv: 5,
            temperature: 0.0,
            topP: 1.0,
            queryMoves: [refUci],
          });
          if (cancelled || controller.signal.aborted) return;
        }

        const record = deriveClientMaiaCalibration({
          gameId: activeGame.game_id,
          moment,
          userElo,
          tierId,
          beforePrediction,
          afterPrediction,
        });
        if (record) {
          byKeyRef.current = { ...byKeyRef.current, [record.cacheKey]: record };
          setByKey((prev) => ({ ...prev, [record.cacheKey]: record }));
          if (!isEphemeral) {
            void db.maiaCalibrations.put(record).catch(() => {
              // Non-fatal: calibration remains visible in memory for this session.
            });
          }
        }
        done += 1;
        setProgress({ completed: done, total: missing.length });
      }

      if (!cancelled && !controller.signal.aborted) {
        setStatus("ready");
      }
    };

    void run().catch((err) => {
      if (cancelled || controller.signal.aborted || isAbortError(err)) return;
      setStatus("error");
      setError(
        err instanceof Error ? err.message : "Failed to calibrate critical moments with Maia-3.",
      );
    });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [
    activeGame,
    enabled,
    isEphemeral,
    prefs.allowHeavyDownloads,
    prefs.maiaTier,
    requiresOptIn,
    tierId,
    timeline,
    userElo,
  ]);

  const enrichMoment = useMemo(() => {
    return (moment: CriticalMomentRecord | null) => {
      if (!moment || !gameId) {
        return { moment, onDeviceSource: null };
      }
      const key = buildCalibrationKey(gameId, moment, userElo, tierId);
      const calibration = byKey[key] ?? null;
      return applyCalibrationToMoment(moment, calibration);
    };
  }, [byKey, gameId, tierId, userElo]);

  const providers = useMemo<MaiaCalibrationProviders>(() => {
    const toPayload = (rec: ClientMaiaCalibration): ClientMaiaCalibrationPayload => ({
      tier_id: rec.tierId,
      maia_best_move_uci: rec.maiaBestMoveUci,
      human_best_move_uci: rec.humanBestMoveUci,
      human_best_move_prob: rec.humanBestMoveProb,
      best_move_human_prob: rec.bestMoveHumanProb,
      practical_trap_score: rec.practicalTrapScore,
    });

    const getExplainPayload = async (ply: number): Promise<ClientMaiaCalibrationPayload | null> => {
      if (!enabled || !activeGame || !activeGame.is_analyzed) return null;
      const moment = activeGame.critical_moments.find((m) => m.ply === ply);
      if (!moment) {
        const move = getAnalyzedPly(activeGame, ply);
        if (!move || requiresOptIn) return null;
        const client = getLazyMaia3Client();
        await client.load({
          tierChoice: prefs.maiaTier,
          allowHeavyDownload: prefs.allowHeavyDownloads,
        });
        const prediction = await client.predict({
          fen: move.fen_before,
          historyFens: timeline.slice(Math.max(0, ply - 8), ply).map((position) => position.fen),
          selfElo: userElo,
          oppoElo: userElo,
          multipv: 1,
          temperature: 0.0,
          topP: 1.0,
        });
        const top = prediction.topMoves[0];
        return top ? { tier_id: tierId, maia_best_move_uci: top.uci } : null;
      }
      if (!moment.dossier || moment.dossier.is_book_position) return null;
      const key = buildCalibrationKey(activeGame.game_id, moment, userElo, tierId);
      const existing = byKeyRef.current[key];
      if (existing) return toPayload(existing);
      if (requiresOptIn) return null;

      const client = getLazyMaia3Client();
      await client.load({
        tierChoice: prefs.maiaTier,
        allowHeavyDownload: prefs.allowHeavyDownloads,
      });
      const beforeEnd = Math.max(0, moment.ply);
      const beforeHistory = timeline
        .slice(Math.max(0, beforeEnd - 8), beforeEnd)
        .map((pos) => pos.fen);
      const beforePrediction = await client.predict({
        fen: moment.fen_before,
        historyFens: beforeHistory,
        selfElo: userElo,
        oppoElo: userElo,
        multipv: 5,
        temperature: 0.0,
        topP: 1.0,
        queryMoves: collectBeforeQueryMoves(moment),
      });
      const refUci = getRefutationQueryMove(moment);
      let afterPrediction = null;
      if (refUci) {
        const afterEnd = Math.min(timeline.length, moment.ply + 1);
        const afterHistory = timeline
          .slice(Math.max(0, afterEnd - 8), afterEnd)
          .map((pos) => pos.fen);
        afterPrediction = await client.predict({
          fen: moment.fen_after,
          historyFens: afterHistory,
          selfElo: userElo,
          oppoElo: userElo,
          multipv: 5,
          temperature: 0.0,
          topP: 1.0,
          queryMoves: [refUci],
        });
      }
      const record = deriveClientMaiaCalibration({
        gameId: activeGame.game_id,
        moment,
        userElo,
        tierId,
        beforePrediction,
        afterPrediction,
      });
      if (!record) return null;
      byKeyRef.current = { ...byKeyRef.current, [record.cacheKey]: record };
      setByKey((prev) => ({ ...prev, [record.cacheKey]: record }));
      if (!isEphemeral) {
        void db.maiaCalibrations.put(record).catch(() => undefined);
      }
      return toPayload(record);
    };

    const getWhatIfPayload = async (
      fenBefore: string,
    ): Promise<ClientMaiaCalibrationPayload | null> => {
      if (!enabled || !activeGame) return null;
      const matchingMoment = activeGame.is_analyzed
        ? activeGame.critical_moments.find((m) => m.fen_before === fenBefore)
        : undefined;
      if (matchingMoment?.dossier?.is_book_position) return null;
      if (matchingMoment) {
        const key = buildCalibrationKey(activeGame.game_id, matchingMoment, userElo, tierId);
        const cached = byKeyRef.current[key];
        if (cached?.maiaBestMoveUci) {
          // Only pass pre-move Maia prediction for What-If since candidate_move_uci may differ.
          return {
            tier_id: cached.tierId,
            maia_best_move_uci: cached.maiaBestMoveUci,
          };
        }
      }
      if (requiresOptIn) return null;
      const client = getLazyMaia3Client();
      await client.load({
        tierChoice: prefs.maiaTier,
        allowHeavyDownload: prefs.allowHeavyDownloads,
      });
      const prediction = await client.predict({
        fen: fenBefore,
        historyFens: [fenBefore],
        selfElo: userElo,
        oppoElo: userElo,
        multipv: 3,
        temperature: 0.0,
        topP: 1.0,
      });
      const topMove = prediction.topMoves[0]?.uci;
      if (!topMove) return null;
      return {
        tier_id: tierId,
        maia_best_move_uci: topMove,
      };
    };

    return { getExplainPayload, getWhatIfPayload };
  }, [
    activeGame,
    enabled,
    isEphemeral,
    prefs.allowHeavyDownloads,
    prefs.maiaTier,
    requiresOptIn,
    tierId,
    timeline,
    userElo,
  ]);

  return { status, progress, error, enrichMoment, providers };
}
