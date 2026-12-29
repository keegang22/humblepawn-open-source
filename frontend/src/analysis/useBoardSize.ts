/** Fits the board to the measured space in its column and keeps the user's preferred size. */
import { useCallback, useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { preference, savePreference } from "../workspace/preferences";

const MIN_SIZE = 240;
const MAX_SIZE = 860;
const BESIDE_BOARD = 60; // eval bar, gap and resize handle
const KEY_STEP = 24;
const PREFERENCE = "boardSize";
/** Header and Games Library strip that stay above the board in the stacked layout. */
const STACKED_CHROME = 130;
/** Below this width the page scrolls as one column. */
const DESKTOP_QUERY = "(min-width: 1024px)";

interface Bounds { fit: number; max: number }

export function useBoardSize(fullscreen: boolean) {
  const columnRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const boardRef = useRef<HTMLDivElement>(null);
  const lastRowRef = useRef<HTMLDivElement>(null);
  const [bounds, setBounds] = useState<Bounds | null>(null);
  const [chosen, setChosen] = useState<number | null>(() => Number(preference(PREFERENCE)) || null);
  const drag = useRef<{ pointer: number; x: number; y: number; size: number; next: number } | null>(null);

  const measure = useCallback(() => {
    const column = columnRef.current, content = contentRef.current;
    const board = boardRef.current, lastRow = lastRowRef.current;
    if (!column?.clientWidth || !content || !board || !lastRow) return;
    const style = getComputedStyle(column);
    const width = Math.min(MAX_SIZE, column.clientWidth
      - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - BESIDE_BOARD);
    // A phone held sideways is wider than it is tall, so the screen height caps the stacked layout.
    let fit = Math.min(width, window.innerHeight - STACKED_CHROME), max = fit;
    if (fullscreen || window.matchMedia(DESKTOP_QUERY).matches) {
      const height = column.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom);
      const contentBox = content.getBoundingClientRect();
      const boardHeight = board.getBoundingClientRect().height;
      // By default everything fits. A larger chosen size may push the graph down, never a rank.
      fit = Math.min(width, height - (contentBox.height - boardHeight));
      max = Math.min(width, height - (lastRow.getBoundingClientRect().bottom - contentBox.top - boardHeight));
    }
    const next = { fit: Math.floor(Math.max(MIN_SIZE, fit)), max: Math.floor(Math.max(MIN_SIZE, max)) };
    setBounds((previous) => previous?.fit === next.fit && previous.max === next.max ? previous : next);
  }, [fullscreen]);

  useLayoutEffect(() => {
    const observer = new ResizeObserver(measure);
    if (columnRef.current) observer.observe(columnRef.current);
    if (contentRef.current) observer.observe(contentRef.current);
    window.addEventListener("resize", measure);
    measure();
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [measure]);

  const clamp = (value: number) => Math.round(Math.max(MIN_SIZE, Math.min(bounds?.max ?? MAX_SIZE, value)));
  const size = bounds ? clamp(chosen ?? bounds.fit) : null;

  function choose(value: number | null) {
    setChosen(value);
    savePreference(PREFERENCE, value === null ? "" : String(value));
  }

  function finishDrag(event: PointerEvent<HTMLButtonElement>) {
    const active = drag.current;
    if (!active || active.pointer !== event.pointerId) return;
    drag.current = null;
    if (active.next !== active.size) choose(active.next);
  }

  const handleProps = {
    onPointerDown(event: PointerEvent<HTMLButtonElement>) {
      if (event.button !== 0 || size === null) return;
      event.preventDefault();
      event.currentTarget.setPointerCapture(event.pointerId);
      drag.current = { pointer: event.pointerId, x: event.clientX, y: event.clientY, size, next: size };
    },
    onPointerMove(event: PointerEvent<HTMLButtonElement>) {
      const active = drag.current;
      if (!active || active.pointer !== event.pointerId) return;
      // The board is centred, so it grows on both sides of a horizontal drag.
      const across = (event.clientX - active.x) * 2, down = event.clientY - active.y;
      active.next = clamp(active.size + (Math.abs(across) > Math.abs(down) ? across : down));
      setChosen(active.next);
    },
    onPointerUp: finishDrag,
    onPointerCancel: finishDrag,
    onDoubleClick: () => choose(null),
    onKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
      if (size === null) return;
      const step = event.key === "ArrowRight" || event.key === "ArrowDown" ? KEY_STEP
        : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -KEY_STEP : 0;
      if (!step && event.key !== "Home") return;
      event.preventDefault();
      event.stopPropagation();
      choose(step ? clamp(size + step) : null);
    },
  };

  return { columnRef, contentRef, boardRef, lastRowRef, size, handleProps };
}
