import { useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import { Chess, type Square } from "chess.js";
import { MoveEntry, PromotionDialog } from "./BoardInput";
import { requiresPromotion, type DrawShape, type SubmitMove } from "../utils/boardInput";
import { playMoveSound, soundFor } from "../board/moveSound";
import { preference } from "../workspace/preferences";
import type { Side } from "../types/api";

interface ChessBoardViewProps {
  fen: string;
  orientation: Side;
  turnColor: Side;
  lastMove?: [Square, Square];
  check: boolean;
  legalDests: Map<Square, Square[]>;
  autoShapes: DrawShape[];
  onUserMove?: SubmitMove;
  fitContainer?: boolean;
}

const names = { k: "king", q: "queen", r: "rook", b: "bishop", n: "knight", p: "pawn" };
const colors = { red: "#ef4444", blue: "#3b82f6", green: "#22c55e", yellow: "#facc15" };
type Gesture = {
  pointer: number;
  from: Square;
  draw: boolean;
  brush: DrawShape["brush"];
  x: number;
  y: number;
};

function Annotation({ shape, squares }: { shape: DrawShape; squares: Square[] }) {
  const a = squares.indexOf(shape.orig);
  const b = squares.indexOf(shape.dest);
  if (a < 0 || b < 0) return null;
  const x = (a % 8) * 100 + 50, y = Math.floor(a / 8) * 100 + 50;
  const dx = (b % 8) * 100 + 50 - x, dy = Math.floor(b / 8) * 100 + 50 - y;
  const length = Math.hypot(dx, dy);
  const color = colors[shape.brush];
  if (!length) return <circle cx={x} cy={y} r="43" stroke={color} strokeWidth="6" fill="none" />;
  return <g transform={`translate(${x} ${y}) rotate(${Math.atan2(dy, dx) * 180 / Math.PI})`} fill={color}>
    <rect x="6" y="-6" width={length - 38} height="12" rx="5" />
    <path d={`M${length - 8},0 l-33,-21 v42 Z`} />
  </g>;
}

// A position change also cancels any active gesture or unconfirmed promotion.
export function ChessBoardView(props: ChessBoardViewProps) {
  const shown = useRef(props.fen);
  useEffect(() => {
    const before = shown.current;
    shown.current = props.fen;
    const sound = soundFor(before, props.fen, props.check);
    if (sound && preference("sound") !== "0") playMoveSound(sound);
  }, [props.fen, props.check]);
  return <PositionBoard key={props.fen + props.orientation} {...props} />;
}

function PositionBoard({ fen, orientation, turnColor, lastMove, check, legalDests,
  autoShapes, onUserMove, fitContainer }: ChessBoardViewProps) {
  const game = useMemo(() => new Chess(fen), [fen]);
  const squares = useMemo(() => {
    const order = Array.from({ length: 64 }, (_, i) =>
      ("abcdefgh"[i % 8] + (8 - Math.floor(i / 8))) as Square);
    return orientation === "white" ? order : order.reverse();
  }, [orientation]);
  const [selected, select] = useState<Square>();
  const [pending, promote] = useState<{ from: Square; to: Square }>();
  const [marks, setMarks] = useState<DrawShape[]>([]);
  const [preview, setPreview] = useState<DrawShape>();
  const [drag, setDrag] = useState<{ from: Square; left: number; top: number }>();
  const gesture = useRef<Gesture | null>(null);

  function play(from: Square, to: Square) {
    select(undefined);
    if (!onUserMove || !legalDests.get(from)?.includes(to)) return;
    if (requiresPromotion(fen, from, to)) promote({ from, to });
    else onUserMove(from, to);
  }

  function choose(square: Square) {
    setMarks([]);
    if (selected && legalDests.get(selected)?.includes(square)) play(selected, square);
    else select(onUserMove && selected !== square && legalDests.has(square) ? square : undefined);
  }

  function locate(event: PointerEvent<HTMLDivElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    const left = (event.clientX - rect.left) / rect.width;
    const top = (event.clientY - rect.top) / rect.height;
    const square = left >= 0 && left < 1 && top >= 0 && top < 1
      ? squares[Math.floor(top * 8) * 8 + Math.floor(left * 8)] : undefined;
    return { square, left, top };
  }

  function reset() {
    gesture.current = null;
    setDrag(undefined);
    setPreview(undefined);
  }

  function start(event: PointerEvent<HTMLDivElement>) {
    if (gesture.current || (event.button !== 0 && event.button !== 2)) return;
    const { square } = locate(event);
    if (!square) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    gesture.current = {
      pointer: event.pointerId, from: square, draw: event.button === 2 || event.shiftKey,
      brush: event.altKey ? "blue" : event.ctrlKey ? "red" : event.shiftKey ? "yellow" : "green",
      x: event.clientX, y: event.clientY,
    };
  }

  function move(event: PointerEvent<HTMLDivElement>) {
    const g = gesture.current;
    if (!g || g.pointer !== event.pointerId) return;
    const { square, left, top } = locate(event);
    if (g.draw) setPreview(square && { orig: g.from, dest: square, brush: g.brush });
    else if (onUserMove && legalDests.has(g.from) && Math.hypot(event.clientX - g.x, event.clientY - g.y) > 4) {
      select(g.from);
      setDrag({ from: g.from, left, top });
    }
  }

  function end(event: PointerEvent<HTMLDivElement>) {
    const g = gesture.current;
    if (!g || g.pointer !== event.pointerId) return;
    const { square } = locate(event);
    reset();
    if (!square) return;
    if (g.draw) {
      const rest = marks.filter(m => m.orig !== g.from || m.dest !== square);
      setMarks(rest.length === marks.length ? [...rest, { orig: g.from, dest: square, brush: g.brush }] : rest);
    } else if (square === g.from) choose(square);
    else play(g.from, square);
  }

  function pieceAt(square: Square) {
    const piece = game.get(square);
    return piece && names[piece.type] + " " + (piece.color === "w" ? "white" : "black");
  }

  return (
    <div className={fitContainer ? "coach-board relative aspect-square w-full"
      : "coach-board relative aspect-square w-full max-w-[min(calc(100vw-68px),520px)] max-h-[min(calc(100vw-68px),520px)] min-h-[220px] min-w-[220px] lg:h-full lg:max-h-[calc(100vh-370px)] lg:max-w-[calc(100vh-370px)]"}>
      <div className="position-grid" role="group" aria-label={`Chessboard, ${turnColor} to move`}
        onPointerDown={start} onPointerMove={move} onPointerUp={end}
        onPointerCancel={reset} onLostPointerCapture={reset} onContextMenu={event => event.preventDefault()}>
        {squares.map((square, i) => {
          const piece = pieceAt(square);
          const target = selected && legalDests.get(selected)?.includes(square);
          const shade = (i % 8 + Math.floor(i / 8)) % 2 ? "dark" : "light";
          const warning = check && piece === "king " + turnColor;
          return <button key={square} type="button" aria-label={square + (piece ? " " + piece : "")}
            aria-pressed={square === selected} tabIndex={onUserMove && (legalDests.has(square) || target) ? 0 : -1}
            className={`board-cell square-${shade}`} data-last={lastMove?.includes(square) || undefined}
            data-check={warning || undefined} onClick={event => { if (event.detail === 0) choose(square); }}>
            {piece && <span className={"board-man " + piece} style={{ opacity: drag?.from === square ? 0.35 : 1 }} />}
            {target && <span className={piece ? "capture-target" : "move-target"} />}
            {i % 8 === 0 && <span className="absolute top-0 left-0.5">{square[1]}</span>}
            {i >= 56 && <span className="absolute bottom-0 right-0.5">{square[0]}</span>}
          </button>;
        })}
        <svg className="absolute inset-0 w-full h-full pointer-events-none opacity-80" viewBox="0 0 800 800" aria-hidden="true">
          {[...autoShapes, ...marks, ...(preview ? [preview] : [])].map((shape, index) =>
            <Annotation key={index} shape={shape} squares={squares} />)}
        </svg>
        {drag && <span className={"board-man floating " + pieceAt(drag.from)}
          style={{ left: drag.left * 100 + "%", top: drag.top * 100 + "%" }} />}
      </div>
      {onUserMove && legalDests.size > 0 && <MoveEntry fen={fen} legalDests={legalDests} submit={onUserMove} />}
      {onUserMove && pending && legalDests.get(pending.from)?.includes(pending.to) &&
        <PromotionDialog {...pending} cancel={() => promote(undefined)} submit={(from, to, choice) => {
          promote(undefined);
          onUserMove(from, to, choice);
        }} />}
    </div>
  );
}
