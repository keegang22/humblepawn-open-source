/** Combines semantic arrow derivation, game win% lookup, and opt-in browser Stockfish/Maia-3 evaluation (paused under Active Recall). */
import { useMemo, useState } from "react";
import type { GameDetailResponse } from "../types/api";
import {
  buildArrowsForMoment,
  buildSemanticArrows,
  buildWhatIfArrows,
} from "../utils/chessHelpers";
import {
  useBrowserMaia3,
  useBrowserStockfish,
  useEnginePreferences,
} from "../engines/useBrowserEngines";
import { useToggle } from "../workspace/preferences";
import type { Review } from "./useReview";

export function useEvaluation(
  review: Review, activeGame: GameDetailResponse | null, analysisElo: number, visible: boolean,
) {
  const {
    activeCriticalMoment, activeRecallAttempt, activeRecallMode, activeWhatIfThread,
    clampedPly, displayedPosition, explorePosition, isRecallLocked, recallViewState,
    variationPlayback, whatIfViewState, timeline,
  } = review;
  const [showRedArrows, setShowRedArrows] = useToggle("threats");
  const [showBlueArrows, setShowBlueArrows] = useToggle("plans");
  const [showGreenArrows, setShowGreenArrows] = useToggle("best");

  // Optional browser-side R2-cached engine toggles (OFF on initial load)
  const {
    prefs: enginePrefs,
    quota: engineQuota,
    crossOriginIsolated,
    updatePrefs: updateEnginePrefs,
  } = useEnginePreferences();
  const [localStockfishEnabled, setLocalStockfishEnabled] = useState(false);
  const [localMaiaEnabled, setLocalMaiaEnabled] = useState(false);
  const semanticArrows = useMemo(() => {
    const visibility = {
      showRed: showRedArrows,
      showBlue: showBlueArrows,
      showGreen: showGreenArrows,
    };
    if (isRecallLocked || variationPlayback) return [];
    if (activeWhatIfThread) {
      return buildWhatIfArrows(
        activeWhatIfThread.latestResponse,
        whatIfViewState,
        displayedPosition.fen,
        visibility,
      );
    }
    if (explorePosition) return [];
    if (activeRecallMode && activeCriticalMoment && activeRecallAttempt) {
      return buildArrowsForMoment(
        activeCriticalMoment,
        recallViewState,
        displayedPosition.fen,
        visibility,
        recallViewState === "before" ? activeRecallAttempt.candidateUci : null,
      );
    }
    return buildSemanticArrows(
      activeGame,
      clampedPly,
      displayedPosition.fen,
      visibility,
    );
  }, [
    activeCriticalMoment,
    activeGame,
    activeRecallAttempt,
    activeRecallMode,
    activeWhatIfThread,
    clampedPly,
    displayedPosition.fen,
    explorePosition,
    isRecallLocked,
    recallViewState,
    showBlueArrows,
    showGreenArrows,
    showRedArrows,
    variationPlayback,
    whatIfViewState,
  ]);

  const currentWinPctWhite = useMemo<number | null>(() => {
    if (!activeGame || !activeGame.is_analyzed) return null;
    if (
      isRecallLocked ||
      variationPlayback ||
      explorePosition ||
      activeWhatIfThread
    ) {
      return null;
    }
    const targetPly =
      activeRecallMode &&
      activeCriticalMoment &&
      activeRecallAttempt &&
      recallViewState === "before"
        ? Math.max(0, activeCriticalMoment.ply - 1)
        : clampedPly;
    if (activeGame.win_pct_series.length > targetPly) {
      return activeGame.win_pct_series[targetPly];
    }
    if (targetPly === 0 && activeGame.plies[0]?.win_pct_white_before != null) {
      return activeGame.plies[0].win_pct_white_before;
    }
    const p = activeGame.plies[targetPly - 1];
    return p?.win_pct_white_after ?? null;
  }, [
    activeCriticalMoment,
    activeGame,
    activeRecallAttempt,
    activeRecallMode,
    activeWhatIfThread,
    clampedPly,
    explorePosition,
    isRecallLocked,
    recallViewState,
    variationPlayback,
  ]);

  const analysisHistoryFens = useMemo(() => {
    // Drop mainline history on branched positions so Maia-3 never conditions on unrelated moves.
    if (explorePosition || variationPlayback || activeWhatIfThread) return [displayedPosition.fen];
    const end = displayedPosition.ply + 1;
    return timeline.slice(Math.max(0, end - 8), end).map((position) => position.fen);
  }, [activeWhatIfThread, displayedPosition, explorePosition, timeline, variationPlayback]);

  const browserStockfish = useBrowserStockfish({
    enabled: localStockfishEnabled && visible && !isRecallLocked,
    fen: displayedPosition.fen,
    prefs: enginePrefs,
    quota: engineQuota,
    crossOriginIsolated,
    depth: 12,
    multipv: 3,
  });

  const browserMaia3 = useBrowserMaia3({
    enabled: localMaiaEnabled && visible && !isRecallLocked,
    fen: displayedPosition.fen,
    historyFens: analysisHistoryFens,
    selfElo: analysisElo,
    oppoElo: analysisElo,
    prefs: enginePrefs,
    quota: engineQuota,
    multipv: 5,
    temperature: 0.0,
    topP: 1.0,
  });

  const evalBarWinPctWhite =
    // Ensure local eval matches the displayed FEN while the worker finishes computing.
    !isRecallLocked && currentWinPctWhite === null && localStockfishEnabled && browserStockfish.state.fen === displayedPosition.fen
      ? browserStockfish.state.whiteWinPct
      : currentWinPctWhite;
  const evalBarSource: "game" | "local" =
    currentWinPctWhite === null && evalBarWinPctWhite !== null ? "local" : "game";

  return {
    showRedArrows, setShowRedArrows, showBlueArrows, setShowBlueArrows, showGreenArrows,
    setShowGreenArrows, semanticArrows, evalBarSource, evalBarWinPctWhite, localStockfishEnabled,
    setLocalStockfishEnabled, localMaiaEnabled, setLocalMaiaEnabled, browserStockfish, browserMaia3,
    updateEnginePrefs, analysisElo,
  };
}

export type Evaluation = ReturnType<typeof useEvaluation>;
