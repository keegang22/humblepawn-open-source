/** Paginated server game library, linked Chess.com/Lichess sync, remote fetches, and debounced browser archive snapshots. */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchRemoteChessComGames,
  importGame,
  listGames,
  saveLichessGames,
} from "../api/client";
import { fetchRecentLichessGames, lichessPreview } from "../api/lichess";
import { saveChessHistory } from "../storage/chessHistory";
import type { GameListItem, RemoteGamePreview } from "../types/api";
import type { Account } from "./useAccount";

export async function saveRemoteGame(game: RemoteGamePreview, username: string, signal?: AbortSignal) {
  if (game.lichess_row) {
    const result = await saveLichessGames(username, [game.lichess_row], signal);
    const gameId = result.game_ids[game.game_id];
    if (!gameId) throw new Error("This Lichess game could not be saved. It may have no moves or belong to another account.");
    return { game_id: gameId, white: game.white, black: game.black, already_existed: !result.imported };
  }
  return importGame({
    pgn: game.pgn, source: game.source, username,
    user_color: game.user_color, game_id: game.game_id,
    time_control: game.time_control, opening_eco: game.opening_eco,
    opening_name: game.opening_name, created_at: game.created_at, is_ephemeral: false,
  }, signal);
}

export function useLibrary(account: Account, setStatusToast: (message: string) => void) {
  const { authUser, settings } = account;
  const [localGames, setLocalGames] = useState<GameListItem[]>([]);
  const [localLoading, setLocalLoading] = useState(false);
  const [drawerError, setDrawerError] = useState<string | null>(null);
  const [syncing, setSyncing] = useState(false);
  const currentFetch = useRef<AbortController | null>(null);
  const currentSync = useRef<AbortController | null>(null);
  const [hasMore, setHasMore] = useState(false);

  const refreshLocalGames = useCallback(async (offset = 0) => {
    currentFetch.current?.abort();
    const controller = new AbortController();
    currentFetch.current = controller;
    setLocalLoading(true);
    try {
      const result = await listGames({ limit: 100, offset, signal: controller.signal });
      if (controller.signal.aborted) return;
      setHasMore(result.games.length === 100);
      setLocalGames((previous) => offset ? [...previous, ...result.games] : result.games);
    } catch (error) {
      if (!controller.signal.aborted) {
        setDrawerError(error instanceof Error ? error.message : "Failed to load games.");
      }
    } finally {
      // Clear loading only for the newest fetch so rapid refreshes do not flicker.
      if (currentFetch.current === controller) setLocalLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshLocalGames();
    return () => {
      currentFetch.current?.abort();
      currentSync.current?.abort();
    };
  }, [refreshLocalGames]);

  const historyUserId = authUser?.user_id;
  useEffect(() => {
    if (!historyUserId) return;
    // Debounce IndexedDB archive snapshots to coalesce rapid library updates.
    const timer = window.setTimeout(() => {
      void saveChessHistory(historyUserId).catch(() => {
        setStatusToast("Could not update browser chess history. Try again in Settings.");
      });
    }, 750);
    return () => window.clearTimeout(timer);
  }, [historyUserId, localGames, setStatusToast]);

  const chesscom = settings?.chesscom_username.trim();
  const lichess = settings?.lichess_username.trim();
  const handleRefreshGames = useCallback(async (automatic = false) => {
    currentSync.current?.abort();
    const controller = new AbortController();
    const { signal } = controller;
    currentSync.current = controller;
    setDrawerError(null);
    setSyncing(true);
    let count = 0;
    const errors: string[] = [];
    const syncs = [
      chesscom && (async () => {
        const result = await fetchRemoteChessComGames(chesscom, 10, signal);
        for (const game of result.games) {
          if (signal.aborted) break;
          const saved = await saveRemoteGame(game, chesscom, signal);
          if (!saved.already_existed) count++;
        }
      }),
      lichess && (async () => {
        const rows = await fetchRecentLichessGames(lichess, 10, signal);
        if (rows.length) count += (await saveLichessGames(lichess, rows, signal)).imported;
      }),
    ];

    for (const sync of syncs) {
      if (!sync || signal.aborted) continue;
      try {
        await sync();
      } catch (error) {
        if (!signal.aborted) errors.push(error instanceof Error ? error.message : "Could not sync games.");
      }
    }
    if (signal.aborted) return;
    if (!automatic || count) await refreshLocalGames();
    if (signal.aborted) return;
    setSyncing(false);
    if (errors.length) setDrawerError(errors.join(" "));
    if (count) setStatusToast(`Synced ${count} new game${count === 1 ? "" : "s"}.`);
    else if (!automatic && !errors.length) setStatusToast("Your games are up to date.");
  }, [chesscom, lichess, refreshLocalGames, setStatusToast]);

  useEffect(() => {
    if (historyUserId && (chesscom || lichess)) void handleRefreshGames(true);
    return () => currentSync.current?.abort();
  }, [historyUserId, chesscom, lichess, handleRefreshGames]);

  const handleFetchRemote = useCallback(
    async (
      platform: "chesscom" | "lichess",
      username: string,
    ): Promise<RemoteGamePreview[]> => {
      setDrawerError(null);
      try {
        if (platform === "chesscom") return (await fetchRemoteChessComGames(username, 20)).games;
        return (await fetchRecentLichessGames(username, 20)).map(row => lichessPreview(row, username));
      } catch (err) {
        const message =
          err instanceof Error
            ? err.message
            : `Failed to fetch ${platform} games.`;
        setDrawerError(message);
        throw err;
      }
    },
    [],
  );

  return {
    localGames, localLoading: localLoading || syncing, drawerError, setDrawerError, refreshLocalGames,
    handleRefreshGames, handleFetchRemote,
    loadMore: hasMore ? () => refreshLocalGames(localGames.length) : undefined,
  };
}

export type Library = ReturnType<typeof useLibrary>;
