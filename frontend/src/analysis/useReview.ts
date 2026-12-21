/** Coordinates authoritative chess.js timeline replay, persisted board orientation, Active Recall locking, and legal move routing. */
import { useCallback, useMemo, useState } from "react";
import { Chess } from "chess.js";
import type { Square as Key } from "chess.js";
import type { BoardStateRef, CriticalMomentRecord, Side } from "../types/api";
import {
  buildTimeline,
  computeLegalDests,
  getStartingPosition,
  gradeActiveRecallAttempt,
  parseUci,
  type ActiveRecallAttempt,
  type ReplayedPosition,
} from "../utils/chessHelpers";
import type { Account } from "../workspace/useAccount";
import type { GameAnalysis } from "../workspace/useGameAnalysis";
import type { WorkspaceControls } from "../workspace/useWorkspace";
import { preference, savePreference } from "../workspace/preferences";
import { useBranches } from "./useBranches";

const DEFAULT_POSITION = getStartingPosition();

export function useReview(game: GameAnalysis, account: Account, controls: WorkspaceControls) {
  const { activeGame, currentPly, setCurrentPly } = game;
  const { setStatusToast } = controls;
  const branches = useBranches(game, account, controls);
  const {
    activeWhatIfThread, setActiveWhatIfKey, whatIfBasePosition, whatIfViewState, openWhatIfForMove,
    explorePosition, setExplorePosition, setExploreLastSan, variationPlayback, setVariationPlayback, setExplainError,
  } = branches;
  const [orientation, changeOrientation] = useState<Side>(() => {
    const saved = preference("orientation");
    return saved === "white" || saved === "black" ? saved : activeGame?.user_color ?? "white";
  });
  const setOrientation = useCallback((update: (side: Side) => Side) => {
    const next = update(orientation);
    savePreference("orientation", next);
    changeOrientation(next);
  }, [orientation]);

  // Active Recall Mode state
  const [activeRecallMode, setActiveRecallMode] = useState(false);
  const [recallAttempts, setRecallAttempts] = useState<
    Record<string, ActiveRecallAttempt>
  >({});
  const [recallNote, setRecallNote] = useState("");
  const [recallViewState, setRecallViewState] =
    useState<BoardStateRef>("before");
  // Authoritative chess.js timeline derived strictly from activeGame.plies
  const timeline = useMemo<ReplayedPosition[]>(() => {
    if (!activeGame) return [DEFAULT_POSITION];
    return buildTimeline(activeGame.plies);
  }, [activeGame]);

  const maxPly = Math.max(0, timeline.length - 1);
  const clampedPly = Math.max(0, Math.min(maxPly, currentPly));
  const mainlinePosition = timeline[clampedPly] ?? DEFAULT_POSITION;

  const activeCriticalMoment = useMemo<CriticalMomentRecord | null>(() => {
    if (!activeGame || !activeGame.is_analyzed || clampedPly < 1) return null;
    return (
      activeGame.critical_moments.find((m) => m.ply === clampedPly) ?? null
    );
  }, [activeGame, clampedPly]);

  const recallKey =
    activeGame && activeCriticalMoment
      ? `${activeGame.game_id}:${activeCriticalMoment.ply}`
      : null;
  const activeRecallAttempt = recallKey ? recallAttempts[recallKey] ?? null : null;
  const isRecallLocked = Boolean(
    activeRecallMode && activeCriticalMoment && !activeRecallAttempt,
  );
  const displayedPosition = useMemo<ReplayedPosition>(() => {
    // Precedence: variation playback > What-If > free explore > Active Recall pre-move > mainline.
    if (variationPlayback && variationPlayback.positions.length > 0) {
      const idx = Math.max(
        0,
        Math.min(
          variationPlayback.positions.length - 1,
          variationPlayback.stepIndex + 1,
        ),
      );
      return variationPlayback.positions[idx];
    }
    if (activeWhatIfThread) {
      if (whatIfViewState === "before" && whatIfBasePosition) {
        return whatIfBasePosition;
      }
      return explorePosition ?? mainlinePosition;
    }
    if (explorePosition) return explorePosition;
    if (isRecallLocked && activeCriticalMoment) {
      return (
        timeline[Math.max(0, activeCriticalMoment.ply - 1)] ?? mainlinePosition
      );
    }
    if (
      activeRecallMode &&
      activeCriticalMoment &&
      activeRecallAttempt &&
      recallViewState === "before"
    ) {
      return (
        timeline[Math.max(0, activeCriticalMoment.ply - 1)] ?? mainlinePosition
      );
    }
    return mainlinePosition;
  }, [
    activeCriticalMoment,
    activeRecallAttempt,
    activeRecallMode,
    activeWhatIfThread,
    explorePosition,
    isRecallLocked,
    mainlinePosition,
    recallViewState,
    timeline,
    variationPlayback,
    whatIfBasePosition,
    whatIfViewState,
  ]);

  const goToPly = useCallback(
    (targetPly: number) => {
      setVariationPlayback(null);
      setExplorePosition(null);
      setExploreLastSan(null);
      setActiveWhatIfKey(null);
      setExplainError(null);
      setRecallNote("");
      setRecallViewState("before");
      setCurrentPly(Math.max(0, Math.min(maxPly, targetPly)));
    },
    [maxPly, setCurrentPly, setActiveWhatIfKey, setExplorePosition, setExploreLastSan, setVariationPlayback, setExplainError],
  );

  // Interactive move handler validated strictly through chess.js
  const handleUserMove = useCallback(
    (from: Key, to: Key, promotion?: string) => {
      const board = new Chess(displayedPosition.fen);
      try {
        const moveResult = board.move({
          from,
          to,
          promotion,
        });
        if (!moveResult) return;

        const candidateUci = `${moveResult.from}${moveResult.to}${moveResult.promotion ?? ""}`;
        const candidateSan = moveResult.san;

        if (isRecallLocked && activeCriticalMoment && recallKey) {
          const attempt = gradeActiveRecallAttempt(
            activeCriticalMoment,
            candidateUci,
            candidateSan,
            recallNote,
          );
          setRecallAttempts((prev) => ({ ...prev, [recallKey]: attempt }));
          setRecallNote("");
          setRecallViewState("before");
          return;
        }

        const viewingBeforeRecallCard = Boolean(
          activeRecallMode &&
            activeCriticalMoment &&
            activeRecallAttempt &&
            recallViewState === "before",
        );
        const nextMainline = activeGame?.plies[clampedPly];
        if (
          // Playing the next mainline move advances currentPly instead of opening a What-If branch.
          !explorePosition &&
          !variationPlayback &&
          !activeWhatIfThread &&
          !viewingBeforeRecallCard &&
          nextMainline &&
          nextMainline.played_uci === candidateUci
        ) {
          goToPly(clampedPly + 1);
          return;
        }

        const fenBefore = displayedPosition.fen;
        const afterSnapshot: ReplayedPosition = {
          ply: displayedPosition.ply,
          fen: board.fen(),
          turn: board.turn() === "w" ? "white" : "black",
          lastMove: [from, to],
          check: board.isCheck(),
          inCheckmate: board.isCheckmate(),
          inStalemate: board.isStalemate(),
          legalDests: computeLegalDests(board),
        };
        openWhatIfForMove(
          fenBefore,
          displayedPosition.ply,
          candidateUci,
          candidateSan,
          afterSnapshot,
        );
      } catch {
        setStatusToast("This move is illegal in the displayed position.");
      }
    },
    [
      activeCriticalMoment,
      activeGame,
      activeRecallAttempt,
      activeRecallMode,
      activeWhatIfThread,
      clampedPly,
      displayedPosition.fen,
      displayedPosition.ply,
      explorePosition,
      goToPly,
      isRecallLocked,
      openWhatIfForMove,
      recallKey,
      recallNote,
      setStatusToast,
      recallViewState,
      variationPlayback,
    ],
  );

  const handleRevealRecall = useCallback(() => {
    if (!activeCriticalMoment || !recallKey) return;
    const attempt: ActiveRecallAttempt = {
      ply: activeCriticalMoment.ply,
      revealedOnly: true,
      candidateUci: null,
      candidateSan: null,
      userNote: recallNote.trim(),
      grade: "revealed",
      headline: "Answer Revealed",
      detail: `Game played ${activeCriticalMoment.played_san} (-${activeCriticalMoment.win_pct_drop.toFixed(1)}% Win%). Stockfish preferred ${activeCriticalMoment.best_san}.`,
      winPctLossVsBest: null,
    };
    setRecallAttempts((prev) => ({ ...prev, [recallKey]: attempt }));
    setRecallNote("");
    setRecallViewState("before");
  }, [activeCriticalMoment, recallKey, recallNote]);

  const handleAskWhatIfForCandidate = useCallback(
    (candidateUci: string, candidateSan: string) => {
      if (!activeCriticalMoment) return;
      const parsed = parseUci(candidateUci);
      if (!parsed) return;
      try {
        const board = new Chess(activeCriticalMoment.fen_before);
        const move = board.move({
          from: parsed.from,
          to: parsed.to,
          promotion: parsed.promotion as "q" | "r" | "b" | "n" | undefined,
        });
        if (!move) return;
        const afterSnapshot: ReplayedPosition = {
          ply: Math.max(0, activeCriticalMoment.ply - 1),
          fen: board.fen(),
          turn: board.turn() === "w" ? "white" : "black",
          lastMove: [parsed.from, parsed.to],
          check: board.isCheck(),
          inCheckmate: board.isCheckmate(),
          inStalemate: board.isStalemate(),
          legalDests: computeLegalDests(board),
        };
        openWhatIfForMove(
          activeCriticalMoment.fen_before,
          Math.max(0, activeCriticalMoment.ply - 1),
          candidateUci,
          candidateSan || move.san,
          afterSnapshot,
        );
      } catch {
        setStatusToast("The candidate move could not be replayed from this position.");
      }
    },
    [activeCriticalMoment, openWhatIfForMove, setStatusToast],
  );

  return {
    ...branches, orientation, setOrientation, activeRecallMode, setActiveRecallMode, recallNote,
    setRecallNote, recallViewState, setRecallViewState, activeRecallAttempt, isRecallLocked,
    activeCriticalMoment, displayedPosition, timeline, maxPly, clampedPly,
    goToPly, handleUserMove, handleRevealRecall, handleAskWhatIfForCandidate,
  };
}

export type Review = ReturnType<typeof useReview>;
