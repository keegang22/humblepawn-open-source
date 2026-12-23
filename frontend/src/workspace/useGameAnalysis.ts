/** Active game loading, SSE/polling analysis streaming, remote import, and ephemeral PGN handling (is_ephemeral skips library). */
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchGameDetail, importGame, streamAnalyzeGame } from "../api/client";
import { requestPersistentStorageOnFirstImport } from "../db/storageHealth";
import type { GameDetailResponse, MatchRevision, RemoteGamePreview, Side } from "../types/api";
import { ANALYZE_ACTION_LABEL } from "../config/brand";
import type { Account } from "./useAccount";
import type { WorkspaceControls } from "./useWorkspace";
import { saveRemoteGame, type Library } from "./useLibrary";

interface AnalysisJobState {
  gameId: string;
  gameLabel: string;
  phase: "starting" | "fast_pass_progress" | "focused_pass_progress";
  completed: number;
  total: number;
  percent: number;
}

export function useGameAnalysis(library: Library, controls: WorkspaceControls, account: Account) {
  const { setDrawerError, refreshLocalGames } = library;
  const { setActiveTab, setStatusToast } = controls;
  const { refreshSettings } = account;
  const [activeGame, setActiveGame] = useState<GameDetailResponse | null>(null);
  const [currentPly, setCurrentPly] = useState(0);
  const [analysisJob, setAnalysisJob] = useState<AnalysisJobState | null>(null);
  const analyzeAbortRef = useRef<AbortController | null>(null);
  const loading = useRef<AbortController | null>(null);
  const opening = useRef<string | null>(null);
  useEffect(() => () => {
    analyzeAbortRef.current?.abort();
    loading.current?.abort();
  }, []);

  const openGame = useCallback(async (gameId: string, resetPly = true) => {
    loading.current?.abort();
    const controller = new AbortController();
    loading.current = controller;
    opening.current = gameId;
    setDrawerError(null);
    try {
      const detail = await fetchGameDetail(gameId, controller.signal);
      if (controller.signal.aborted) return;
      setActiveGame(detail);
      if (resetPly) {
        setCurrentPly(0);
        setActiveTab("analysis");
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setDrawerError(err instanceof Error ? err.message : "Failed to load game details.");
      }
    }
  }, [setDrawerError, setActiveTab]);

  const runAnalysisStream = useCallback(
    async (gameId: string, gameLabel: string, isEphemeral = false) => {
      if (analyzeAbortRef.current) {
        analyzeAbortRef.current.abort();
      }
      if (opening.current !== gameId) await openGame(gameId);
      const controller = new AbortController();
      analyzeAbortRef.current = controller;
      setDrawerError(null);
      setAnalysisJob({
        gameId,
        gameLabel,
        phase: "starting",
        completed: 0,
        total: 0,
        percent: 0,
      });

      try {
        const done = await streamAnalyzeGame(gameId, {
          signal: controller.signal,
          onProgress: (evt) => {
            setAnalysisJob({
              gameId,
              gameLabel,
              phase: evt.event,
              completed: evt.completed,
              total: evt.total,
              percent: evt.percent,
            });
          },
        });
        if (controller.signal.aborted) return;
        setStatusToast(
          isEphemeral
            ? `Found ${done.critical_moments_count} key moments. This pasted game stays temporary.`
            : `Found ${done.critical_moments_count} key moments and queued ${done.drills_enqueued} puzzles.`,
        );
        await Promise.all([
          isEphemeral ? Promise.resolve() : refreshLocalGames(),
          refreshSettings(),
        ]);
        // Reload only if this game is still selected so slow jobs never hijack navigation.
        if (opening.current === gameId && !controller.signal.aborted) await openGame(gameId, false);
      } catch (err) {
        if ((err as { name?: string })?.name === "AbortError") {
          if (analyzeAbortRef.current === controller) setStatusToast("Progress closed. The server can finish this analysis.");
        } else {
          setDrawerError(
            err instanceof Error ? err.message : "Game analysis failed.",
          );
        }
      } finally {
        // Guard against clearing state belonging to a newer analysis job.
        if (analyzeAbortRef.current === controller) {
          analyzeAbortRef.current = null;
          setAnalysisJob(null);
        }
      }
    },
    [openGame, refreshLocalGames, refreshSettings, setDrawerError, setStatusToast],
  );

  const handleCancelAnalysis = useCallback(() => {
    analyzeAbortRef.current?.abort();
  }, []);

  const handleImportAndAnalyzeRemote = useCallback(
    async (game: RemoteGamePreview, username: string) => {
      setDrawerError(null);
      try {
        const imported = await saveRemoteGame(game, username);
        void requestPersistentStorageOnFirstImport();
        await refreshLocalGames();
        await openGame(imported.game_id, true);
        await runAnalysisStream(
          imported.game_id,
          `${imported.white} vs ${imported.black}`,
          false,
        );
      } catch (err) {
        setDrawerError(
          err instanceof Error ? err.message : "Failed to import remote game.",
        );
      }
    },
    [openGame, refreshLocalGames, runAnalysisStream, setDrawerError],
  );

  // Only a finished Play AI revision can request persistence through this path.
  const handleImportAndAnalyzePgn = useCallback(
    async (
      pgn: string,
      userColor: Side | null,
      analyzeNow: boolean,
      provenance: true | MatchRevision = true,
    ) => {
      setDrawerError(null);
      try {
        const imported = await importGame({
          pgn,
          source: "pgn",
          user_color: userColor,
          is_ephemeral: provenance === true,
          match: provenance === true ? undefined : provenance,
        });
        const isEphemeral = imported.is_ephemeral !== false;
        if (isEphemeral !== (provenance === true)) {
          throw new Error("Unexpected game storage mode. Reopen the game and try again.");
        }
        if (!isEphemeral) {
          void requestPersistentStorageOnFirstImport();
          await refreshLocalGames();
        }
        await openGame(imported.game_id, true);
        if (analyzeNow) {
          await runAnalysisStream(
            imported.game_id,
            `${imported.white} vs ${imported.black}`,
            isEphemeral,
          );
        } else {
          setStatusToast(
            isEphemeral
              ? `This PGN stays temporary. Select ${ANALYZE_ACTION_LABEL} when ready.`
              : "Game imported! Ready to analyze.",
          );
        }
      } catch (err) {
        const message =
          err instanceof Error ? err.message : "Failed to load PGN.";
        setDrawerError(message);
        throw err;
      }
    },
    [openGame, refreshLocalGames, runAnalysisStream, setDrawerError, setStatusToast],
  );

  return {
    activeGame, setActiveGame, currentPly, setCurrentPly, analysisJob, openGame, runAnalysisStream,
    handleCancelAnalysis, handleImportAndAnalyzePgn, handleImportAndAnalyzeRemote,
  };
}

export type GameAnalysis = ReturnType<typeof useGameAnalysis>;
