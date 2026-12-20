/** Ephemeral variation playback, exploration snapshots, single-move coaching requests, and keyed What-If threads. */
import { useCallback, useMemo, useState } from "react";
import { explainMove, submitWhatIf } from "../api/client";
import type { WhatIfThreadState } from "../components/WhatIfChat";
import type {
  BoardStateRef,
  CitedVariation,
  CriticalMomentRecord,
  WhatIfResponse,
} from "../types/api";
import {
  buildPositionFromFen,
  buildVariationPositions,
  type ReplayedPosition,
  type VariationPlaybackState,
} from "../utils/chessHelpers";
import type { Account } from "../workspace/useAccount";
import type { GameAnalysis } from "../workspace/useGameAnalysis";
import type { WorkspaceControls } from "../workspace/useWorkspace";

export function useBranches(game: GameAnalysis, account: Account, controls: WorkspaceControls) {
  const { activeGame, setActiveGame } = game;
  const { byokHeaders, recordUsageSpend, refreshSettings } = account;
  const { setStatusToast } = controls;
  const [explorePosition, setExplorePosition] =
    useState<ReplayedPosition | null>(null);
  const [exploreLastSan, setExploreLastSan] = useState<string | null>(null);
  // Clickable variation playback state (never mutates mainline currentPly)
  const [variationPlayback, setVariationPlayback] =
    useState<VariationPlaybackState | null>(null);

  // Coaching generation state
  const [isExplaining, setIsExplaining] = useState(false);
  const [explainError, setExplainError] = useState<string | null>(null);

  // What-If interactive sandbox threads keyed by gameId::fenBefore::candidateUci
  const [whatIfThreads, setWhatIfThreads] = useState<
    Record<string, WhatIfThreadState>
  >({});
  const [activeWhatIfKey, setActiveWhatIfKey] = useState<string | null>(null);
  const [whatIfViewState, setWhatIfViewState] =
    useState<BoardStateRef>("after");
  const [whatIfSubmittingKey, setWhatIfSubmittingKey] = useState<string | null>(
    null,
  );
  const activeWhatIfThread = activeWhatIfKey
    ? whatIfThreads[activeWhatIfKey] ?? null
    : null;

  const whatIfBasePosition = useMemo<ReplayedPosition | null>(() => {
    if (!activeWhatIfThread) return null;
    return buildPositionFromFen(
      activeWhatIfThread.fenBefore,
      activeWhatIfThread.basePly,
    );
  }, [activeWhatIfThread]);

  const openWhatIfForMove = useCallback(
    (
      fenBefore: string,
      basePly: number,
      candidateUci: string,
      candidateSan: string,
      afterSnapshot: ReplayedPosition,
    ) => {
      const gameKey = activeGame?.game_id ?? "no-game";
      const threadKey = `${gameKey}::${fenBefore}::${candidateUci}`;
      setVariationPlayback(null);
      setExplorePosition(afterSnapshot);
      setExploreLastSan(candidateSan);
      if (!activeGame) return;
      setWhatIfViewState("after");
      setWhatIfThreads((prev) => {
        if (prev[threadKey]) return prev;
        return {
          ...prev,
          [threadKey]: {
            key: threadKey,
            gameId: gameKey,
            fenBefore,
            fenAfter: afterSnapshot.fen,
            basePly,
            candidateMoveUci: candidateUci,
            candidateMoveSan: candidateSan,
            draftQuestion: `Why couldn't I play ${candidateSan} here?`,
            history: [],
            turns: [],
            latestResponse: null,
            error: null,
          },
        };
      });
      setActiveWhatIfKey(threadKey);
    },
    [activeGame],
  );

  const handleExplainMove = useCallback(
    async (ply: number, forceRefresh = false) => {
      if (!activeGame) return;
      const targetGameId = activeGame.game_id;
      setIsExplaining(true);
      setExplainError(null);
      try {
        const res = await explainMove(
          targetGameId,
          ply,
          { force_refresh: forceRefresh },
          byokHeaders,
        );
        recordUsageSpend(res.usage);
        setActiveGame((prev) => {
          // Ignore stale coaching reply if the user switched games mid-request.
          if (!prev || prev.game_id !== targetGameId) return prev;
          return {
            ...prev,
            critical_moments: prev.critical_moments.map((cm) =>
              cm.ply === ply
                ? {
                    ...cm,
                    coaching: res.explanation,
                    explanation_outcome: res.explanation.explanation_outcome,
                    explanation_reason: res.explanation.explanation_reason,
                    explanation_model: res.explanation.explanation_model,
                  }
                : cm,
            ),
          };
        });
        void refreshSettings();
      } catch (err) {
        setExplainError(
          err instanceof Error
            ? err.message
            : "Failed to generate coaching explanation.",
        );
      } finally {
        setIsExplaining(false);
      }
    },
    [activeGame, byokHeaders, recordUsageSpend, refreshSettings, setActiveGame],
  );

  const handleSelectCoachingVariation = useCallback(
    (
      moment: CriticalMomentRecord,
      variation: CitedVariation,
      variationIndex: number,
      stepIndex: number,
    ) => {
      const baseFen =
        variation.board_state === "before"
          ? moment.fen_before
          : moment.fen_after;
      const basePly =
        variation.board_state === "before"
          ? Math.max(0, moment.ply - 1)
          : moment.ply;
      const { positions, validMovesSan } = buildVariationPositions(
        baseFen,
        basePly,
        variation.moves_san,
      );
      if (validMovesSan.length === 0) {
        setStatusToast("Could not replay this variation from the position.");
        return;
      }
      const clampedStep = Math.max(
        0,
        Math.min(validMovesSan.length - 1, stepIndex),
      );
      setActiveWhatIfKey(null);
      setExplorePosition(null);
      setExploreLastSan(null);
      setVariationPlayback({
        source: "coaching",
        sourceKey: `coaching-${moment.game_id}-${moment.ply}`,
        variationIndex,
        baseFen,
        basePly,
        boardState: variation.board_state,
        purpose: variation.purpose,
        movesSan: validMovesSan,
        stepIndex: clampedStep,
        positions,
      });
    },
    [setStatusToast],
  );

  const handleSelectWhatIfVariation = useCallback(
    (
      thread: WhatIfThreadState,
      response: WhatIfResponse,
      variation: CitedVariation,
      variationIndex: number,
      stepIndex: number,
    ) => {
      const turnIdx = thread.turns.findIndex((t) => t.response === response);
      const sourceKey = `whatif-${thread.key}-${Math.max(0, turnIdx)}`;
      const baseFen =
        variation.board_state === "before"
          ? response.fen_before
          : response.fen_after;
      const basePly =
        thread.basePly + (variation.board_state === "after" ? 1 : 0);
      const { positions, validMovesSan } = buildVariationPositions(
        baseFen,
        basePly,
        variation.moves_san,
      );
      if (validMovesSan.length === 0) {
        setStatusToast("Could not replay this variation from the position.");
        return;
      }
      const clampedStep = Math.max(
        0,
        Math.min(validMovesSan.length - 1, stepIndex),
      );
      setVariationPlayback({
        source: "what_if",
        sourceKey,
        variationIndex,
        baseFen,
        basePly,
        boardState: variation.board_state,
        purpose: variation.purpose,
        movesSan: validMovesSan,
        stepIndex: clampedStep,
        positions,
      });
    },
    [setStatusToast],
  );

  const handleReturnFromVariation = useCallback(() => {
    setVariationPlayback(null);
  }, []);

  const handleWhatIfDraftChange = useCallback(
    (value: string) => {
      if (!activeWhatIfKey) return;
      setWhatIfThreads((prev) => {
        const current = prev[activeWhatIfKey];
        if (!current) return prev;
        return {
          ...prev,
          [activeWhatIfKey]: { ...current, draftQuestion: value },
        };
      });
    },
    [activeWhatIfKey],
  );

  const handleCloseWhatIf = useCallback(() => {
    setVariationPlayback((prev) => (prev?.source === "what_if" ? null : prev));
    setActiveWhatIfKey(null);
    setExplorePosition(null);
    setExploreLastSan(null);
  }, []);

  const handleSubmitWhatIf = useCallback(async () => {
    if (!activeGame || !activeWhatIfThread) return;
    const question = activeWhatIfThread.draftQuestion.trim();
    if (!question) return;
    const threadKey = activeWhatIfThread.key;
    const gameId = activeGame.game_id;
    const historySnapshot = activeWhatIfThread.history;

    setWhatIfSubmittingKey(threadKey);
    setVariationPlayback((prev) => (prev?.source === "what_if" ? null : prev));
    setWhatIfThreads((prev) => {
      const current = prev[threadKey];
      if (!current) return prev;
      return {
        ...prev,
        [threadKey]: { ...current, error: null },
      };
    });

    try {
      const res = await submitWhatIf(
        gameId,
        {
          fen: activeWhatIfThread.fenBefore,
          candidate_move_uci: activeWhatIfThread.candidateMoveUci,
          user_question: question,
          chat_history: historySnapshot,
        },
        byokHeaders,
      );
      recordUsageSpend(res.usage);

      setWhatIfThreads((prev) => {
        const current = prev[threadKey];
        if (!current) return prev;
        return {
          ...prev,
          [threadKey]: {
            ...current,
            draftQuestion: "",
            history: [
              ...current.history,
              { role: "user", content: question },
              { role: "assistant", content: res.answer },
            ],
            turns: [
              ...current.turns,
              {
                id: `${Date.now()}-${current.turns.length}`,
                question,
                response: res,
              },
            ],
            latestResponse: res,
            error: null,
          },
        };
      });
      setWhatIfViewState("after");
      void refreshSettings();
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : "What-If analysis failed.";
      setWhatIfThreads((prev) => {
        const current = prev[threadKey];
        if (!current) return prev;
        return {
          ...prev,
          [threadKey]: { ...current, error: msg },
        };
      });
    } finally {
      // Clear only if this thread still owns the active in-flight submission.
      setWhatIfSubmittingKey((prev) => (prev === threadKey ? null : prev));
    }
  }, [
    activeGame,
    activeWhatIfThread,
    byokHeaders,
    recordUsageSpend,
    refreshSettings,
  ]);

  return {
    activeWhatIfKey, activeWhatIfThread, setActiveWhatIfKey, whatIfBasePosition, whatIfViewState,
    setWhatIfViewState, whatIfSubmittingKey, handleSubmitWhatIf, openWhatIfForMove, handleWhatIfDraftChange,
    handleCloseWhatIf, handleSelectWhatIfVariation, handleSelectCoachingVariation, handleReturnFromVariation,
    explorePosition, setExplorePosition, exploreLastSan, setExploreLastSan, variationPlayback, setVariationPlayback,
    isExplaining, explainError, setExplainError, handleExplainMove,
  };
}
