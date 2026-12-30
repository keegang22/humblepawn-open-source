/** Coordinates Play AI match turns, optimistic previews, take-back pauses, turn undo, 409 revision locks, and post-game import. */
import { useEffect, useMemo, useRef, useState } from "react";
import { Chess } from "chess.js";
import type { Square as Key } from "chess.js";
import { ApiError, submitSparringMove, undoSparringTurn, updateMatchSettings } from "../api/client";
import { useEnginePreferences } from "../engines/useBrowserEngines";
import type { CoachRegistryEntry, MatchRevision, SavedMatch, Side } from "../types/api";
import { DEFAULT_TOKEN_CAP } from "./coachSettings";
import { computeLocalOpponentMove, disposeSparringStockfishClient } from "./localOpponent";
import { displayedPosition, type MovePreview, type PendingBlunder } from "./position";

export interface MatchProps {
  match: SavedMatch;
  coach: CoachRegistryEntry;
  updateMatch: (match: SavedMatch) => void;
  openMenu: () => void;
  onAnalyzeFinishedGame: (pgn: string, userColor: Side, match: MatchRevision) => Promise<void>;
}

export function useMatch({ match, coach, updateMatch, onAnalyzeFinishedGame }: MatchProps) {
  const { settings, position, session_id, revision } = match;
  const userColor = settings.user_color ?? "white";
  const { prefs: enginePrefs, quota: engineQuota, resolvedStockfishTierId, updatePrefs: updateEnginePrefs } =
    useEnginePreferences();
  useEffect(() => () => {
    disposeSparringStockfishClient();
  }, []);
  const [orientation, setOrientation] = useState<Side>(userColor);
  const [pendingBlunder, setPendingBlunder] = useState<PendingBlunder | null>(null);
  const [previewBestMove, setPreviewBestMove] = useState(false);
  const [preview, setPreview] = useState<MovePreview | null>(null);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [action, setAction] = useState<"move" | "undo" | "import" | "settings" | null>(null);
  const [liveTakeBack, setLiveTakeBack] = useState(settings.live_take_back_coach ?? true);
  const [targetOpenings, setTargetOpenings] = useState(settings.target_weakest_openings ?? false);
  const sending = useRef(false);
  const busy = action !== null;
  const blocked = busy || conflict;
  const board = useMemo(() => displayedPosition(
    position, userColor, pendingBlunder, previewBestMove, preview, blocked,
  ), [position, userColor, pendingBlunder, previewBestMove, preview, blocked]);

  function showFailure(problem: unknown) {
    // Lock board on 409 revision conflict so stale moves cannot overwrite newer server state.
    if (problem instanceof ApiError && problem.status === 409) setConflict(true);
    setError(problem instanceof Error ? problem.message : "The match could not be updated.");
  }

  async function sendMove(moveUci: string, allowBlunder: boolean, optimistic: MovePreview) {
    if (sending.current || blocked) return;
    sending.current = true;
    setAction("move");
    setPreview(optimistic);
    setError(null);
    try {
      const options = {
        coach_id: settings.coach_id,
        bot_elo: settings.bot_elo,
        user_color: userColor,
        target_weakest_openings: targetOpenings,
        live_take_back_coach: liveTakeBack,
        zero_personality: settings.zero_personality ?? false,
        speak_to_me: settings.speak_to_me ?? false,
        token_cap: settings.token_cap ?? DEFAULT_TOKEN_CAP,
        context_window_tokens: settings.context_window_tokens ?? null,
      };
      let reply = await submitSparringMove({
        ...options, fen: position.fen, moves_uci: position.moves_uci, move_uci: moveUci,
        match: { session_id, revision }, allow_blunder: allowBlunder, defer_bot_move: true,
      });
      setPreviewBestMove(false);
      if (reply.take_back_triggered && reply.take_back_hint) {
        setPendingBlunder({
          fenBefore: reply.fen_before, fenAfterUser: reply.fen_after_user,
          userMoveUci: reply.user_move_uci, hint: reply.take_back_hint,
        });
        setFeedback("");
        return;
      }
      if (reply.awaiting_client_reply) {
        const localReply = await computeLocalOpponentMove({
          fen: reply.fen_after_user,
          botElo: settings.bot_elo ?? coach.engine_config.default_elo,
          prefs: enginePrefs,
        });
        reply = await submitSparringMove({
          ...options,
          fen: position.fen,
          moves_uci: position.moves_uci,
          move_uci: moveUci,
          match: { session_id, revision },
          allow_blunder: true,
          bot_move_uci: localReply.moveUci,
          bot_move_source: localReply.source,
        });
      }
      setPendingBlunder(null);
      updateMatch({
        session_id, revision: revision + 1, settings: { ...settings, ...options }, position: reply,
      });
      const line = reply.bot_move_source === "opening_book_weakness" && reply.targeted_opening_name
        ? ` in ${reply.targeted_opening_name}` : "";
      setFeedback(reply.bot_move_san ? `Opponent played ${reply.bot_move_san}${line}.` : "");
    } catch (problem) {
      showFailure(problem);
    } finally {
      sending.current = false;
      setPreview(null);
      setAction(null);
    }
  }

  function play(from: Key, to: Key, promotion?: string) {
    if (!board.canUserMove || sending.current) return;
    const chess = new Chess(position.fen);
    try {
      const move = chess.move({ from, to, promotion });
      const uci = `${move.from}${move.to}${move.promotion ?? ""}`;
      void sendMove(uci, false, { fen: chess.fen(), lastMove: [from, to] });
    } catch {
      setError("That move is illegal in the current position.");
    }
  }

  function continueAnyway() {
    if (!pendingBlunder) return;
    const { userMoveUci, fenAfterUser } = pendingBlunder;
    const from = userMoveUci.slice(0, 2) as Key;
    const to = userMoveUci.slice(2, 4) as Key;
    void sendMove(userMoveUci, true, { fen: fenAfterUser, lastMove: [from, to] });
  }

  // Playing Black reserves ply 1 for the bot's opening move, so undo needs > 1 ply.
  const canUndo = !blocked && (pendingBlunder !== null || position.moves_uci.length > Number(userColor === "black"));
  async function undo() {
    if (!canUndo || sending.current) return;
    setError(null);
    if (pendingBlunder) {
      setPendingBlunder(null);
      setPreviewBestMove(false);
      setFeedback("Try a different move.");
      return;
    }
    sending.current = true;
    setAction("undo");
    try {
      updateMatch(await undoSparringTurn({ session_id, revision }));
      setFeedback("Restored the previous turn.");
    } catch (problem) {
      showFailure(problem);
    } finally {
      sending.current = false;
      setAction(null);
    }
  }

  async function setPersonality(on: boolean) {
    if (sending.current || blocked) return;
    sending.current = true;
    setAction("settings");
    setError(null);
    try {
      updateMatch(await updateMatchSettings({
        session_id, revision, zero_personality: !on, speak_to_me: settings.speak_to_me ?? false,
        token_cap: settings.token_cap || DEFAULT_TOKEN_CAP,
        context_window_tokens: settings.context_window_tokens ?? null,
      }));
    } catch (problem) {
      showFailure(problem);
    } finally {
      sending.current = false;
      setAction(null);
    }
  }

  const canAnalyze = !blocked && position.game_over && !!position.pgn && position.moves_uci.length > 0;
  async function analyze() {
    if (!canAnalyze || sending.current) return;
    sending.current = true;
    setError(null);
    setAction("import");
    try {
      await onAnalyzeFinishedGame(position.pgn, userColor, { session_id, revision });
    } catch (problem) {
      showFailure(problem);
    } finally {
      sending.current = false;
      setAction(null);
    }
  }

  return {
    userColor, orientation, setOrientation, board, position, error, feedback, blocked, busy, action,
    pendingBlunder, previewBestMove, setPreviewBestMove, liveTakeBack, setLiveTakeBack,
    targetOpenings, setTargetOpenings,
    enginePrefs, engineQuota, resolvedStockfishTierId, updateEnginePrefs,
    play, continueAnyway, canUndo, undo, analyze, canAnalyze, setPersonality,
  };
}

export type Match = ReturnType<typeof useMatch>;
