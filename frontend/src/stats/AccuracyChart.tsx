import { useState } from "react";
import type { AccuracyPoint } from "../types/api";
import { formatShortDate } from "../utils/chessHelpers";

const left = 58;
const width = 640;
const top = 14;
const height = 170;
const y = (percent: number) => top + height * (1 - Math.min(100, Math.max(0, percent)) / 100);
const card = "min-w-0 self-start rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4 lg:col-span-7";

export function AccuracyChart({ points, openGame }: {
  points: AccuracyPoint[];
  openGame: (id: string) => void;
}) {
  const [picked, pick] = useState<string | null>(null);
  const found = points.findIndex(point => point.game_id === picked);
  const index = found >= 0 ? found : points.length - 1;
  const current = points[index];
  if (!current) {
    return (
      <section className={card}>
        <h2 className="text-base font-semibold">Your accuracy over time</h2>
        <p className="mt-2 text-sm text-[var(--text-secondary)]">Accuracy needs a saved game with your side recorded.</p>
      </section>
    );
  }

  const x = (i: number) => left + width * (points.length > 1 ? i / (points.length - 1) : 0.5);
  const line = (direction: -1 | 0 | 1) => points.map((p, i) => {
    const deviation = p.variance == null ? 0 : Math.sqrt(p.variance);
    return `${x(i)},${y(p.estimate + deviation * direction)}`;
  });
  const band = [...line(1), ...line(-1).reverse()].join(" ");
  return (
    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">Your accuracy over time</h2>
        <span className="text-xs text-[var(--text-secondary)]">Oldest to newest · {points.length} scored</span>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-[var(--text-secondary)]">
        <span className="inline-flex items-center gap-2"><span className="h-2 w-2 rounded-full bg-[var(--text-secondary)]" />Game accuracy</span>
        <span className="inline-flex items-center gap-2"><span className="h-0.5 w-5 bg-sky-700 dark:bg-sky-400" />Kalman estimate</span>
        {current.variance !== null && <span>Shading shows ±1 standard deviation</span>}
      </div>
      <svg viewBox="0 0 710 204" className="mt-3 w-full touch-pan-y text-sky-700 dark:text-sky-400"
        role="img" aria-label="Individual game accuracy and estimated trend. Select a game below for values."
        onPointerMove={event => {
          const rect = event.currentTarget.getBoundingClientRect();
          const fraction = ((event.clientX - rect.left) * 710 / rect.width - left) / width;
          const i = Math.round(Math.min(1, Math.max(0, fraction)) * (points.length - 1));
          pick(points[i].game_id);
        }}>
        {[0, 25, 50, 75, 100].map(tick => (
          <g key={tick}>
            <line x1={left} x2={left + width} y1={y(tick)} y2={y(tick)} stroke="var(--border-subtle)" />
            <text x={left - 7} y={y(tick) + 5} textAnchor="end" className="text-[26px] lg:text-[16px]" fill="var(--text-secondary)">{tick}</text>
          </g>
        ))}
        {current.variance !== null && <polygon fill="currentColor" opacity={0.14} points={band} />}
        <line x1={x(index)} x2={x(index)} y1={top} y2={top + height} stroke="var(--text-muted)" strokeDasharray="3 4" />
        <polyline fill="none" stroke="currentColor" strokeWidth={2.5} points={line(0).join(" ")} />
        {points.map((p, i) => <circle key={p.game_id} cx={x(i)} cy={y(p.raw_accuracy)}
          r={index === i ? 5 : 3} fill="var(--text-secondary)" />)}
        <circle cx={x(index)} cy={y(current.estimate)} fill="var(--bg-panel)" stroke="currentColor" strokeWidth={2.5} r={6} />
      </svg>
      {points.length > 1 && (
        <input type="range" name="inspectGame" aria-label="Inspect game accuracy" min={1} max={points.length} value={index + 1}
          aria-valuetext={`Game ${index + 1}, ${current.raw_accuracy.toFixed(1)} percent`}
          onChange={event => pick(points[Number(event.target.value) - 1].game_id)}
          className="mb-2 block h-8 w-full accent-sky-700 dark:accent-sky-400" />
      )}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg bg-[var(--bg-elevated)] px-3 py-2 text-sm tabular-nums">
        <button className="font-semibold underline" type="button" onClick={() => openGame(current.game_id)}>
          Game {index + 1} · {formatShortDate(current.created_at)}
        </button>
        <span>Played {current.raw_accuracy.toFixed(1)}%</span>
        <span className="font-semibold text-sky-800 dark:text-sky-300">Estimate {current.estimate.toFixed(1)}%</span>
        <span className="text-xs text-[var(--text-secondary)]">
          {current.variance === null ? "Uncertainty needs another game" : `±${Math.sqrt(current.variance).toFixed(2)} points`}
        </span>
      </div>
    </section>
  );
}
