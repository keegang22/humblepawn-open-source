/** Imperative Chessground wrapper synced from chess.js props with ResizeObserver redraws, promotion modal, and move entry. */
import { MoveEntry, PromotionDialog } from "./BoardInput";
import { requiresPromotion, type SubmitMove } from "../utils/boardInput";
import { useEffect, useRef, useState } from "react";
import { Chessground } from "chessground";
import type { Api } from "chessground/api";
import type { Config } from "chessground/config";
import type { DrawShape } from "chessground/draw";
import type { Key } from "chessground/types";
import type { Side } from "../types/api";

interface ChessBoardViewProps {
  fen: string;
  orientation: Side;
  turnColor: Side;
  lastMove?: [Key, Key];
  check: boolean;
  legalDests: Map<Key, Key[]>;
  autoShapes: DrawShape[];
  onUserMove?: SubmitMove;
  fullscreen?: boolean;
  fitContainer?: boolean;
}

const SEMANTIC_BRUSHES = {
  red: { key: "r", color: "#ef4444", opacity: 0.9, lineWidth: 11 },
  blue: { key: "b", color: "#3b82f6", opacity: 0.9, lineWidth: 10 },
  green: { key: "g", color: "#22c55e", opacity: 0.92, lineWidth: 11 },
  yellow: { key: "y", color: "#facc15", opacity: 0.85, lineWidth: 9 },
};

export function ChessBoardView({
  fen,
  orientation,
  turnColor,
  lastMove,
  check,
  legalDests,
  autoShapes,
  onUserMove,
  fullscreen = false,
  fitContainer = false,
}: ChessBoardViewProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const apiRef = useRef<Api | null>(null);
  const [pending, setPending] = useState<{ fen: string; from: Key; to: Key } | null>(null);
  // Drop pending promotion picker automatically if the board FEN changed externally.
  const promoting = pending?.fen === fen && legalDests.get(pending.from)?.includes(pending.to);

  function after(from: Key, to: Key) {
    if (!legalDests.get(from)?.includes(to)) {
      apiRef.current?.set({ fen, turnColor, lastMove });
      return;
    }
    if (requiresPromotion(fen, from, to)) {
      setPending({ fen, from, to });
      return;
    }
    onUserMove?.(from, to);
  }

  useEffect(() => {
    if (pending && !promoting) setPending(null);
  }, [pending, promoting]);

  // Mount Chessground once and wire ResizeObserver for smooth drawer/window resizing
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const initialConfig: Config = {
      fen,
      orientation,
      turnColor,
      coordinates: true,
      animation: {
        enabled: true,
        duration: 180,
      },
      highlight: {
        lastMove: true,
        check: true,
      },
      movable: {
        free: false,
        color: turnColor,
        dests: legalDests,
        showDests: true,
        rookCastle: false,
        events: { after },
      },
      draggable: {
        enabled: true,
        showGhost: true,
      },
      drawable: {
        enabled: true,
        visible: true,
        eraseOnClick: false,
        brushes: SEMANTIC_BRUSHES,
        autoShapes,
      },
    };

    const api = Chessground(el, initialConfig);
    apiRef.current = api;

    let rafId: number | null = null;
    const observer = new ResizeObserver(() => {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
      }
      rafId = window.requestAnimationFrame(() => {
        rafId = null;
        api.redrawAll();
      });
    });
    observer.observe(el);

    return () => {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
      }
      observer.disconnect();
      api.destroy();
      apiRef.current = null;
    };
    // Mount once; incremental updates flow through api.set() below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Synchronize board state strictly from chess.js-derived props
  useEffect(() => {
    const api = apiRef.current;
    if (!api) return;

    api.set({
      fen,
      orientation,
      turnColor,
      lastMove,
      check,
      movable: {
        free: false,
        color: turnColor,
        dests: legalDests,
        showDests: true,
        rookCastle: false,
        events: { after },
      },
      drawable: {
        enabled: true,
        visible: true,
        eraseOnClick: false,
        brushes: SEMANTIC_BRUSHES,
        autoShapes,
      },
    });
  }, [fen, orientation, turnColor, lastMove, check, legalDests, autoShapes, onUserMove, pending]);

  return (
    <div
      className={
        fitContainer ? "coach-board relative aspect-square w-full" : fullscreen
          ? "coach-board relative aspect-square h-[min(calc(100vw-84px),calc(100vh-150px))] w-[min(calc(100vw-84px),calc(100vh-150px))] min-h-[220px] min-w-[220px]"
          : "coach-board relative aspect-square w-full max-w-[min(calc(100vw-68px),520px)] max-h-[min(calc(100vw-68px),520px)] min-h-[220px] min-w-[220px] lg:h-full lg:max-h-[calc(100vh-370px)] lg:max-w-[calc(100vh-370px)]"
      }
    >
      <div ref={containerRef} className="h-full w-full" />
      {onUserMove && legalDests.size > 0 && (
        <MoveEntry fen={fen} legalDests={legalDests} submit={onUserMove} />
      )}
      {onUserMove && promoting && pending && (
        <PromotionDialog from={pending.from} to={pending.to} cancel={() => setPending(null)}
          submit={(from, to, choice) => {
            setPending(null);
            onUserMove(from, to, choice);
          }}
        />
      )}
    </div>
  );
}
