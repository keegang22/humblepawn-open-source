/** Stats filter bar (platform, game range, UTC dates, time controls) and collapsible public archive preview/batch runner. */
import { ChevronDown, Loader2, RefreshCw } from "lucide-react";
import { ANALYZE_ACTION_LABEL } from "../config/brand";
import type { AnalysisMode, PlatformScope, RangeAnchor } from "../types/api";
import { formatCost, RANGE_PRESET_OPTIONS, TIME_CONTROL_OPTIONS, type RangePresetKey } from "./filters";
import type { Stats } from "./useStats";

const control = "mt-1 h-10 w-full min-w-0 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-2 text-sm font-normal text-[var(--text-primary)]";
const label = "min-w-0 text-xs font-semibold text-[var(--text-secondary)]";
const button = "inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-[var(--border-strong)] px-3 py-2 text-sm font-semibold hover:bg-[var(--bg-hover)] disabled:cursor-not-allowed disabled:opacity-60";
const primary = "inline-flex min-h-10 items-center justify-center gap-2 rounded-lg bg-emerald-700 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-800 disabled:cursor-not-allowed disabled:opacity-60";

function Archive({ stats: s, openSettings }: { stats: Stats; openSettings: () => void }) {
  const { estimate, progress, result, batchRunning, analysisMode, spend } = s;
  const provider = s.provider === "openai" ? "OpenAI API" : "Gemini";
  const count = estimate?.matching_games ?? 0;
  return (
    <details className="group mt-4 border-t border-[var(--border-subtle)] pt-3">
      <summary className="flex cursor-pointer list-none flex-wrap items-center gap-2 text-sm font-semibold">
        <ChevronDown size={16} className="transition-transform group-open:rotate-180" />
        Import and analyze public games
        <span className="text-xs font-normal text-[var(--text-secondary)]">
          {batchRunning ? "In progress" : analysisMode === "local" ? "Local engine · $0" : provider}
        </span>
      </summary>
      <p className="mt-3 text-xs leading-relaxed text-[var(--text-secondary)]">
        Preview checks up to 200 recent games per platform. The filters above apply to each preview.
        Saved games and the current public archives may differ.{" "}
        <button type="button" onClick={openSettings} className="font-semibold underline">Linked accounts</button>
      </p>
      <fieldset disabled={batchRunning} className="mt-3 grid min-w-0 gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {s.platformScope !== "lichess" && (
          <label className={label}>Chess.com username
            <input name="chessComUser" className={control} autoComplete="off" value={s.chesscomUser}
              onChange={e => s.setChesscomUser(e.target.value)} />
          </label>
        )}
        {s.platformScope !== "chesscom" && (
          <label className={label}>Lichess username
            <input name="lichessUser" className={control} autoComplete="off" value={s.lichessUser}
              onChange={e => s.setLichessUser(e.target.value)} />
          </label>
        )}
        <label className={label}>Analysis mode
          <select name="analysisMode" className={control} value={analysisMode} onChange={e => s.setAnalysisMode(e.target.value as AnalysisMode)}>
            <option value="local">Local engine · $0</option>
            <option value="ai">{provider} · {s.model === "smart_hybrid" ? "Smart Hybrid" : s.model}</option>
          </select>
        </label>
      </fieldset>
      {analysisMode === "ai" && (
        <p className="mt-3 text-xs text-[var(--text-secondary)]">
          {!spend.connected ? `Set up a ${provider} key in the wallet to begin.`
            : s.atCap ? "Your spending cap has been reached."
            : "The provider charges for explanations. Set credit limits with the provider before starting."}
        </p>
      )}
      <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" className={button} disabled={s.estimating || !s.hasUsername || !!s.invalid || batchRunning}
          onClick={() => void s.previewArchive()}>
          {s.estimating ? <><Loader2 size={16} className="animate-spin" />Checking archives…</> : "Preview games"}
        </button>
        {estimate && count > 0 && (
          <button type="button" className={primary} disabled={!s.canStart} onClick={() => void s.runBatch()}>
            {ANALYZE_ACTION_LABEL} {count} {count === 1 ? "game" : "games"} · {analysisMode === "local"
              ? "$0" : `${formatCost(estimate.min_cost_usd)}–${formatCost(estimate.max_cost_usd)} est.`}
          </button>
        )}
      </div>
      <div aria-live="polite" className="mt-2 text-xs leading-relaxed text-[var(--text-secondary)]">
        {!s.hasUsername && <p>Enter a public username to preview the games.</p>}
        {estimate && (
          <>
            <p>{count} of {estimate.total_available_games} available games match this range.</p>
            {analysisMode === "ai" && count > 0 && (
              <p>Estimated {estimate.expected_moments_per_game} decisions per game. {estimate.tooltip}</p>
            )}
          </>
        )}
        {batchRunning && (
          <div className="space-y-1">
            {progress && progress.stage !== "fetching" ? (
              <>
                <p>{progress.completed} of {progress.total} processed · {progress.current_game_label}</p>
                <progress className="w-full accent-emerald-700" max={100} value={progress.percent} />
              </>
            ) : <p>Reading the selected games…</p>}
            <p>Keep this tab open while the server finishes.</p>
          </div>
        )}
        {result && <p className="font-semibold text-emerald-800 dark:text-emerald-300">
          {result.imported_count} imported · {result.analyzed_count} analyzed · {result.skipped_count} skipped · {result.drills_enqueued} puzzles added
        </p>}
        {s.batchError && <p role="alert" className="text-rose-800 dark:text-rose-300">{s.batchError}</p>}
      </div>
    </details>
  );
}

export function StatsControls({ stats: s, openSettings }: { stats: Stats; openSettings: () => void }) {
  return (
    <section aria-label="Stats filters" className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4">
      <fieldset disabled={s.batchRunning} className="min-w-0">
        <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
          <label className={label}>Platform
            <select name="platform" className={control} value={s.platformScope}
              onChange={event => s.setPlatformScope(event.target.value as PlatformScope)}>
              <option value="combined">All saved games</option>
              <option value="chesscom">Chess.com</option>
              <option value="lichess">Lichess</option>
            </select>
          </label>
          <label className={label}>Game range
            <select name="timeRange" className={control} value={s.rangePreset}
              onChange={event => s.setRangePreset(event.target.value as RangePresetKey)}>
              {RANGE_PRESET_OPTIONS.map(opt => <option key={opt.key} value={opt.key}>{opt.label}</option>)}
            </select>
          </label>
          <label className={label}>From (UTC)
            <input name="fromDate" type="date" max={s.toDate || undefined} value={s.fromDate} className={control}
              onChange={event => s.setFromDate(event.target.value)} />
          </label>
          <label className={label}>Through (UTC)
            <input name="toDate" type="date" min={s.fromDate || undefined} value={s.toDate} className={control}
              onChange={event => s.setToDate(event.target.value)} />
          </label>
        </div>
        {s.rangePreset === "custom" && (
          <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3">
            <label className={`${label} col-span-2 sm:col-span-1`}>Count from
              <select name="anchor" value={s.customAnchor} className={control} onChange={event => s.setCustomAnchor(event.target.value as RangeAnchor)}>
                <option value="most_recent">Newest game</option>
                <option value="first_played">Oldest game</option>
              </select>
            </label>
            <label className={label}>First game number
              <input name="startGame" className={control} type="number" min={1} value={s.customStart || ""}
                onChange={e => s.setCustomStart(Number(e.target.value))} />
            </label>
            <label className={label}>Last game number
              <input name="endGame" className={control} type="number" min={s.customStart || 1} value={s.customEnd || ""}
                onChange={e => s.setCustomEnd(Number(e.target.value))} />
            </label>
          </div>
        )}
        <div className="mt-4 flex flex-wrap items-center gap-2" role="group" aria-label="Time controls">
          {TIME_CONTROL_OPTIONS.map(({ id, label: name }) => (
            <button type="button" key={id} aria-pressed={s.timeControls.includes(id)} onClick={() => s.toggleTimeControl(id)}
              className="min-h-9 rounded-full border border-[var(--border-strong)] px-3 text-xs font-semibold aria-pressed:border-sky-400 aria-pressed:bg-sky-100 aria-pressed:text-sky-900 dark:aria-pressed:border-sky-500/40 dark:aria-pressed:bg-sky-500/20 dark:aria-pressed:text-sky-300">
              {name}
            </button>
          ))}
          {(s.fromDate || s.toDate) && <button type="button" className="px-2 text-xs underline"
            onClick={() => { s.setFromDate(""); s.setToDate(""); }}>Clear dates</button>}
          <button type="button" className={`${button} ml-auto`} onClick={s.refresh} disabled={s.loading || !!s.invalid}>
            <RefreshCw size={14} className={s.loading ? "animate-spin" : ""} />Refresh
          </button>
        </div>
      </fieldset>
      {s.invalid && <div role="alert" className="mt-2 text-sm text-rose-800 dark:text-rose-300">{s.invalid}</div>}
      <Archive stats={s} openSettings={openSettings} />
    </section>
  );
}
