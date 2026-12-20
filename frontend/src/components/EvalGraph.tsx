/** Interactive SVG Win% evaluation chart with pointer scrubbing, keyboard slider controls, and critical-moment dots. */
import { useMemo, useRef, useState, type PointerEvent } from "react";
import { EyeOff, Play, Sparkles } from "lucide-react";
import type { CriticalMomentRecord, PlySummary } from "../types/api";
import {
  MOVE_LABEL_META,
  formatWinPct,
  getDisplaySymbol,
} from "../utils/chessHelpers";

interface EvalGraphProps {
  winPctSeries: number[];
  plies: PlySummary[];
  criticalMoments: CriticalMomentRecord[];
  currentPly: number;
  isAnalyzed: boolean;
  isAnalyzing: boolean;
  hideEval?: boolean;
  onSelectPly: (ply: number) => void;
  onAnalyzeNow?: () => void;
}

const VIEW_WIDTH = 720;
const VIEW_HEIGHT = 112;
const PAD_X = 10;
const PAD_Y = 10;
const PLOT_W = VIEW_WIDTH - PAD_X * 2;
const PLOT_H = VIEW_HEIGHT - PAD_Y * 2;
const MID_Y = PAD_Y + PLOT_H / 2;

export function EvalGraph({
  winPctSeries,
  plies,
  criticalMoments,
  currentPly,
  isAnalyzed,
  isAnalyzing,
  hideEval = false,
  onSelectPly,
  onAnalyzeNow,
}: EvalGraphProps) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [hoverPly, setHoverPly] = useState<number | null>(null);
  const [isDragging, setIsDragging] = useState(false);

  const series = useMemo(() => {
    if (!isAnalyzed || plies.length === 0) return [];
    // Rebuild from per-ply evals only when winPctSeries omits the starting position.
    const measured = winPctSeries.length === plies.length + 1
      ? winPctSeries
      : [plies[0].win_pct_white_before, ...plies.map(ply => ply.win_pct_white_after)];
    return measured.every((score): score is number => score != null && Number.isFinite(score))
      ? measured : [];
  }, [winPctSeries, plies, isAnalyzed]);

  const criticalSet = useMemo(() => {
    const map = new Map<number, CriticalMomentRecord>();
    for (const cm of criticalMoments) map.set(cm.ply, cm);
    return map;
  }, [criticalMoments]);

  const maxPly = Math.max(0, series.length - 1);

  const xFor = (ply: number) =>
    maxPly === 0 ? PAD_X + PLOT_W / 2 : PAD_X + (ply / maxPly) * PLOT_W;

  const yFor = (winPctWhite: number) => {
    const clamped = Math.max(0, Math.min(100, winPctWhite));
    return PAD_Y + ((100 - clamped) / 100) * PLOT_H;
  };

  const { linePath, whiteAreaPath, blackAreaPath } = useMemo(() => {
    if (series.length === 0) {
      return { linePath: "", whiteAreaPath: "", blackAreaPath: "" };
    }
    const pts = series.map((val, idx) => ({
      x: maxPly === 0 ? PAD_X + PLOT_W / 2 : PAD_X + (idx / maxPly) * PLOT_W,
      y: PAD_Y + ((100 - Math.max(0, Math.min(100, val))) / 100) * PLOT_H,
    }));
    const line = pts
      .map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(2)},${p.y.toFixed(2)}`)
      .join(" ");
    const firstX = pts[0].x.toFixed(2);
    const lastX = pts[pts.length - 1].x.toFixed(2);
    const closedToMid = `${line} L${lastX},${MID_Y.toFixed(2)} L${firstX},${MID_Y.toFixed(2)} Z`;
    return {
      linePath: line,
      whiteAreaPath: closedToMid,
      blackAreaPath: closedToMid,
    };
  }, [series, maxPly]);

  const plyFromClientX = (clientX: number): number | null => {
    const el = svgRef.current;
    if (!el || maxPly === 0) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return null;
    const svgX = ((clientX - rect.left) / rect.width) * VIEW_WIDTH;
    const norm = Math.max(0, Math.min(1, (svgX - PAD_X) / PLOT_W));
    return Math.round(norm * maxPly);
  };

  const handlePointerMove = (e: PointerEvent<SVGSVGElement>) => {
    const ply = plyFromClientX(e.clientX);
    if (ply === null) return;
    setHoverPly(ply);
    if (isDragging) {
      onSelectPly(ply);
    }
  };

  const handlePointerDown = (e: PointerEvent<SVGSVGElement>) => {
    const ply = plyFromClientX(e.clientX);
    if (ply === null) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    setIsDragging(true);
    onSelectPly(ply);
  };

  if (hideEval) {
    return (
      <div className="flex h-20 shrink-0 items-center justify-center gap-2.5 rounded-xl border border-indigo-400 bg-indigo-50 px-4 text-xs text-indigo-900 dark:border-indigo-500/35 dark:bg-indigo-500/8 dark:text-indigo-200">
        <EyeOff className="h-4 w-4 shrink-0 text-indigo-700 dark:text-indigo-400" />
        <span>
          Evaluation graph hidden during <strong>Active Recall</strong>. Play a
          candidate move or click Reveal to compare.
        </span>
      </div>
    );
  }

  if (!isAnalyzed || series.length < 2) {
    return (
      <div className="flex h-20 shrink-0 items-center justify-between gap-4 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-4">
        <div className="flex items-center gap-2.5 text-xs text-[var(--text-secondary)]">
          <Sparkles className="h-4 w-4 text-sky-700 dark:text-sky-400" />
          <span>
            {plies.length === 0
              ? "Select a game or paste a PGN to see the Win% evaluation curve."
              : isAnalyzed ? "This game is missing one or more evaluations."
              : "Run Stockfish analysis to plot Win% swings and turning points."}
          </span>
        </div>
        {plies.length > 0 && onAnalyzeNow && (
          <button
            type="button"
            disabled={isAnalyzing}
            onClick={onAnalyzeNow}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-emerald-400 bg-emerald-100 px-3 py-1.5 text-xs font-semibold text-emerald-900 hover:bg-emerald-200 disabled:opacity-50 dark:border-emerald-500/40 dark:bg-emerald-500/20 dark:text-emerald-300 dark:hover:bg-emerald-500/30"
          >
            <Play className="h-3.5 w-3.5" />
            {isAnalyzing ? "Analyzing..." : "Analyze"}
          </button>
        )}
      </div>
    );
  }

  const clampedCurrent = Math.max(0, Math.min(maxPly, currentPly));
  const currentX = xFor(clampedCurrent);
  const currentY = yFor(series[clampedCurrent]);

  const inspectedPly = Math.min(hoverPly ?? clampedCurrent, maxPly);
  const inspectedWin = series[inspectedPly];
  const inspectedSummary = inspectedPly >= 1 ? plies[inspectedPly - 1] : null;
  const inspectedMoveLabel = inspectedSummary
    ? `${Math.ceil(inspectedSummary.ply / 2)}${
        inspectedSummary.mover === "white" ? "." : "..."
      } ${inspectedSummary.played_san}`
    : "Start position";
  const inspectedSymbol = inspectedSummary
    ? getDisplaySymbol(inspectedSummary.label, inspectedSummary.symbol)
    : "";

  return (
    <div className="shrink-0 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-2 shadow-sm">
      <div className="mb-1 flex flex-wrap items-center justify-between gap-1 px-1 text-[11px]">
        <div className="flex items-center gap-2">
          <span className="font-semibold uppercase tracking-wide text-[var(--text-secondary)]">
            Win% Graph
          </span>
          <span className="font-mono text-[var(--text-secondary)]">
            {inspectedMoveLabel}
            {inspectedSymbol && inspectedSummary?.label ? (
              <span
                className={`ml-1 font-bold ${MOVE_LABEL_META[inspectedSummary.label].textClass}`}
              >
                {inspectedSymbol}
              </span>
            ) : null}
          </span>
        </div>
        <div className="flex items-center gap-3 tabular-nums">
          <span className="text-[var(--text-secondary)]">
            White:{" "}
            <strong className="text-[var(--text-primary)]">
              {formatWinPct(inspectedWin)}
            </strong>
          </span>
          <span className="text-[var(--text-secondary)] hidden sm:inline">
            Black:{" "}
            <strong className="text-[var(--text-primary)]">
              {formatWinPct(100 - inspectedWin)}
            </strong>
          </span>
        </div>
      </div>

      <svg
        ref={svgRef}
        viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
        className="h-20 w-full cursor-pointer touch-pan-y select-none overflow-hidden rounded-lg bg-[var(--bg-elevated)]"
        onPointerMove={handlePointerMove}
        onPointerDown={handlePointerDown}
        onPointerUp={() => setIsDragging(false)}
        onPointerCancel={() => setIsDragging(false)}
        onPointerLeave={() => {
          setHoverPly(null);
          setIsDragging(false);
        }}
        role="slider"
        tabIndex={0}
        aria-valuemin={0}
        aria-valuemax={maxPly}
        aria-valuenow={clampedCurrent}
        aria-valuetext={`Ply ${clampedCurrent} · White ${series[clampedCurrent].toFixed(1)}%`}
        aria-label="White win chance by move"
        onKeyDown={event => {
          const targets: Record<string, number> = {
            ArrowLeft: clampedCurrent - 1, ArrowRight: clampedCurrent + 1,
            ArrowDown: clampedCurrent - 1, ArrowUp: clampedCurrent + 1, Home: 0, End: maxPly,
          };
          const target = targets[event.key];
          if (target === undefined) return;
          event.preventDefault();
          // Stop slider arrows/Home/End from also triggering window-level board shortcuts.
          event.stopPropagation();
          setHoverPly(null);
          onSelectPly(Math.min(maxPly, Math.max(0, target)));
        }}
      >
        <defs>
          <clipPath id="eval-clip-white">
            <rect x={PAD_X} y={PAD_Y} width={PLOT_W} height={PLOT_H / 2} />
          </clipPath>
          <clipPath id="eval-clip-black">
            <rect x={PAD_X} y={MID_Y} width={PLOT_W} height={PLOT_H / 2} />
          </clipPath>
        </defs>

        {/* Subtle background grid lines */}
        <line
          x1={PAD_X}
          x2={PAD_X + PLOT_W}
          y1={PAD_Y + PLOT_H * 0.25}
          y2={PAD_Y + PLOT_H * 0.25}
          stroke="rgba(148,163,184,0.12)"
          strokeWidth={1}
        />
        <line
          x1={PAD_X}
          x2={PAD_X + PLOT_W}
          y1={PAD_Y + PLOT_H * 0.75}
          y2={PAD_Y + PLOT_H * 0.75}
          stroke="rgba(148,163,184,0.12)"
          strokeWidth={1}
        />

        {/* White advantage fill (above 50%) */}
        <path
          d={whiteAreaPath}
          clipPath="url(#eval-clip-white)"
          fill="var(--board-light)" fillOpacity={0.8}
        />

        {/* Black advantage fill (below 50%) */}
        <path
          d={blackAreaPath}
          clipPath="url(#eval-clip-black)"
          fill="var(--board-dark)" fillOpacity={0.8}
          stroke="rgba(148, 163, 184, 0.25)"
          strokeWidth={0.5}
        />

        {/* 50% equilibrium dashed line */}
        <line
          x1={PAD_X}
          x2={PAD_X + PLOT_W}
          y1={MID_Y}
          y2={MID_Y}
          stroke="var(--text-muted)"
          strokeDasharray="4 4"
          strokeWidth={1}
        />

        {/* Evaluation curve stroke */}
        <path
          d={linePath}
          fill="none"
          stroke="var(--text-primary)"
          strokeWidth={1.75}
          strokeLinejoin="round"
        />

        {/* Hover guide line */}
        {hoverPly !== null && hoverPly !== clampedCurrent && (
          <line
            x1={xFor(hoverPly)}
            x2={xFor(hoverPly)}
            y1={PAD_Y}
            y2={PAD_Y + PLOT_H}
            stroke="rgba(148,163,184,0.45)"
            strokeWidth={1}
            strokeDasharray="2 2"
          />
        )}

        {/* Critical turning-point markers */}
        {plies.map((p) => {
          const isKey = p.is_critical || criticalSet.has(p.ply);
          if (!isKey || p.ply > maxPly) return null;
          const meta = p.label ? MOVE_LABEL_META[p.label] : null;
          const cx = xFor(p.ply);
          const cy = yFor(series[p.ply]);
          const isSelected = p.ply === clampedCurrent;
          const fill = meta?.dotColor ?? "#f87171";
          return (
            <g
              key={p.ply}
              onClick={(e) => {
                e.stopPropagation();
                onSelectPly(p.ply);
              }}
            >
              <circle
                cx={cx}
                cy={cy}
                r={isSelected ? 5.5 : 3.8}
                fill={fill}
                stroke="#0f172a"
                strokeWidth={1.5}
              />
            </g>
          );
        })}

        {/* Active ply vertical cursor + dot */}
        <line
          x1={currentX}
          x2={currentX}
          y1={PAD_Y}
          y2={PAD_Y + PLOT_H}
          stroke="var(--text-secondary)"
          strokeWidth={1.5}
        />
        <circle
          cx={currentX}
          cy={currentY}
          r={4.8}
          fill="#38bdf8"
          stroke="var(--text-primary)"
          strokeWidth={1.6}
        />
      </svg>
    </div>
  );
}
