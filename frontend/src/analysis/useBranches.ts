/** Ephemeral variation playback, exploration snapshots, single-move coaching requests, and keyed What-If threads. */
import { useCallback, useMemo, useRef, useState, type RefObject } from "react";
import { explainMove, submitWhatIf } from "../api/client";
import type { WhatIfThreadState } from "../components/WhatIfChat";
import type {
  BoardStateRef,
  CitedVariation,
  CoachingVariationOrigin,
  WhatIfResponse,
} from "../types/api";
import {
  buildVariationPositions,
  type ReplayedPosition,
  type VariationPlaybackState,
} from "../utils/chessHelpers";
import type { Account } from "../workspace/useAccount";
import type { GameAnalysis } from "../workspace/useGameAnalysis";
import type { WorkspaceControls } from "../workspace/useWorkspace";
import type { MaiaCalibrationProviders } from "./useMaiaCalibration";
import { continueExploration, type ScratchpadPly } from "./scratchpad";
import { coachingStateAt, moveCoachingKey, type MoveCoachingState } from "./moveCoaching";

interface ExplorationStep {
  position: ReplayedPosition;
  san: string | null;
  whatIfKey: string | null;
  scratchpadPly?: ScratchpadPly;
}

interface Exploration {
  steps: ExplorationStep[];
  index: number;
}

export function useBranches(
  game: GameAnalysis,
  account: Account,
  controls: WorkspaceControls,
  maiaProvidersRef?: RefObject<MaiaCalibrationProviders | null>,
) {
  const { activeGame, currentPly, setActiveGame } = game;
  const { byokHeaders, recordUsageSpend, refreshSettings } = account;
  const { setStatusToast } = controls;
  const [exploration, setExploration] = useState<Exploration | null>(null);
  const scratchpadMoves = useMemo(() => {
    if (activeGame || !exploration) return [];
    return exploration.steps.flatMap((step) => step.scratchpadPly ? [step.scratchpadPly] : []);
  }, [activeGame, exploration]);
  // Clickable variation playback state (never mutates mainline currentPly)
  const [variationPlayback, setVariationPlayback] =
    useState<VariationPlaybackState | null>(null);

  // Coaching generation state
  const [coachingStates, setCoachingStates] = useState<Record<string, MoveCoachingState>>({});
  const pendingCoaching = useRef(new Set<string>());
  const activeCoaching = coachingStateAt(coachingStates, activeGame, currentPly);

  // What-If interactive sandbox threads keyed by gameId::fenBefore::candidateUci
  const [whatIfThreads, setWhatIfThreads] = useState<
    Record<string, WhatIfThreadState>
  >({});
  const [whatIfViewState, setWhatIfViewState] =
    useState<BoardStateRef>("after");
  const [whatIfSubmittingKey, setWhatIfSubmittingKey] = useState<string | null>(
    null,
  );
  const activeWhatIfKey = exploration?.steps[exploration.index].whatIfKey ?? null;
  const activeWhatIfThread = activeWhatIfKey
    ? whatIfThreads[activeWhatIfKey] ?? null
    : null;

  const explorationPly = (exploration?.index ?? 0) -
    Number(Boolean(activeWhatIfThread && whatIfViewState === "before"));
  const exploreStep = exploration?.steps[explorationPly];

  const goToExplorationPly = useCallback((ply: number) => {
    setExploration((prev) => prev && {
      ...prev,
      index: Math.max(0, Math.min(prev.steps.length - 1, ply)),
    });
    setWhatIfViewState("after");
  }, []);

  const clearExploration = useCallback(() => setExploration(null), []);

  const openWhatIfForMove = useCallback(
    (
      basePosition: ReplayedPosition,
      candidateUci: string,
      candidateSan: string,
      afterSnapshot: ReplayedPosition,
      scratchpadPly?: ScratchpadPly,
    ) => {
      const { fen: fenBefore, ply: basePly } = basePosition;
      const gameKey = activeGame?.game_id ?? "no-game";
      const threadKey = `${gameKey}::${fenBefore}::${candidateUci}`;
      setVariationPlayback(null);
      setWhatIfViewState("after");
      setExploration((prev) => continueExploration<ExplorationStep>(
        prev?.steps ?? [],
        explorationPly,
        { position: basePosition, san: null, whatIfKey: null },
        {
          position: afterSnapshot,
          san: candidateSan,
          whatIfKey: activeGame ? threadKey : null,
          scratchpadPly,
        },
      ));
      if (!activeGame) return;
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
    },
    [activeGame, explorationPly],
  );

  const handleExplainMove = useCallback(
    async (ply: number, forceRefresh = false) => {
      const key = moveCoachingKey(activeGame, ply);
      if (!activeGame || !key || pendingCoaching.current.has(key)) return;
      const targetGameId = activeGame.game_id;
      const critical = activeGame.critical_moments.some((moment) => moment.ply === ply);
      pendingCoaching.current.add(key);
      setCoachingStates((prev) => ({
        ...prev, [key]: { ...prev[key], pending: true, error: undefined },
      }));
      try {
        const maiaCalibration = maiaProvidersRef?.current
          ? await maiaProvidersRef.current.getExplainPayload(ply).catch(() => null)
          : null;
        const res = await explainMove(
          targetGameId,
          ply,
          {
            force_refresh: forceRefresh,
            ...(maiaCalibration ? { maia_calibration: maiaCalibration } : {}),
          },
          byokHeaders,
        );
        recordUsageSpend(res.usage);
        if (res.game_id !== targetGameId || res.ply !== ply) {
          throw new Error("The coaching response did not match the requested move.");
        }
        if (!critical) {
          setCoachingStates((prev) => ({ ...prev, [key]: { pending: false, explanation: res.explanation } }));
        } else setActiveGame((prev) => {
          if (!prev || moveCoachingKey(prev, ply) !== key) return prev;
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
        const error = err instanceof Error ? err.message : "Failed to generate coaching explanation.";
        setCoachingStates((prev) => ({ ...prev, [key]: { ...prev[key], pending: false, error } }));
      } finally {
        pendingCoaching.current.delete(key);
        setCoachingStates((prev) => ({ ...prev, [key]: { ...prev[key], pending: false } }));
      }
    },
    [activeGame, byokHeaders, maiaProvidersRef, recordUsageSpend, refreshSettings, setActiveGame],
  );

  const handleSelectCoachingVariation = useCallback(
    (
      moment: CoachingVariationOrigin,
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
      clearExploration();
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
    [clearExploration, setStatusToast],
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
    clearExploration();
  }, [clearExploration]);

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
      const maiaCalibration = maiaProvidersRef?.current
        ? await maiaProvidersRef.current
            .getWhatIfPayload(activeWhatIfThread.fenBefore)
            .catch(() => null)
        : null;
      const res = await submitWhatIf(
        gameId,
        {
          fen: activeWhatIfThread.fenBefore,
          candidate_move_uci: activeWhatIfThread.candidateMoveUci,
          user_question: question,
          chat_history: historySnapshot,
          ...(maiaCalibration ? { maia_calibration: maiaCalibration } : {}),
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
    maiaProvidersRef,
    recordUsageSpend,
    refreshSettings,
  ]);

  return {
    activeWhatIfKey, activeWhatIfThread, whatIfViewState,
    setWhatIfViewState, whatIfSubmittingKey, handleSubmitWhatIf, openWhatIfForMove, handleWhatIfDraftChange,
    handleCloseWhatIf, handleSelectWhatIfVariation, handleSelectCoachingVariation, handleReturnFromVariation,
    explorePosition: exploreStep?.position ?? null,
    exploreLastSan: exploreStep?.san ?? null,
    explorationPly, explorationMaxPly: exploration ? exploration.steps.length - 1 : 0,
    scratchpadMoves,
    goToExplorationPly, clearExploration, variationPlayback, setVariationPlayback,
    isExplaining: activeCoaching?.pending ?? false,
    explainError: activeCoaching?.error ?? null,
    ordinaryCoaching: activeCoaching?.explanation ?? null,
    handleExplainMove,
  };
}
