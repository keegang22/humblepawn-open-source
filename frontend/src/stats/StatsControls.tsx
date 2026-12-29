/** Stats filter bar (platform, game range, UTC dates, time controls) and the collapsible panel that imports and analyzes public games. */
import { ChevronDown, Loader2, RefreshCw } from "lucide-react";
import { ANALYZE_ACTION_LABEL } from "../config/brand";
import type { AnalysisMode, PlatformScope, RangeAnchor } from "../types/api";
import { formatCost, RANGE_PRESET_OPTIONS, TIME_CONTROL_OPTIONS, type RangePresetKey } from "./filters";
import type { Stats } from "./useStats";

const control = "mt-1 block h-10 w-full min-w-0 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-2 text-sm font-normal text-[var(--text-primary)]";
const label = "min-w-0 text-xs font-semibold text-[var(--text-secondary)]";
const button = "inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-[var(--border-strong)] px-3 py-2 text-sm font-semibold hover:bg-[var(--bg-hover)] disabled:cursor-not-allowed disabled:opacity-60";
const primary = "inline-flex min-h-10 items-center justify-center gap-2 rounded-lg bg-emerald-700 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-800 disabled:cursor-not-allowed disabled:opacity-60";

const PLATFORMS = [["chesscom", "Chess.com"], ["lichess", "Lichess"]] as const;

function JobControls({ stats: s }: { stats: Stats }) {
  const { job } = s;
  if (!job) return null;
  const totals = s.batchRunning && s.counts ? s.counts : job;
  const active = s.batchRunning || job.running;
  const analyzing = job.selection.task !== "import";
  const total = job.selection.task === "analyze" ? totals.total : 0;
  return (
    <div className="mt-3 rounded-lg border border-[var(--border-strong)] p-3">
      <p className="text-sm font-semibold">
        {analyzing ? "Local analysis" : "Chess.com import"} · {active ? "In progress" : "Paused"}
      </p>
      <div className="mt-2 grid grid-cols-2 gap-1 text-xs tabular-nums text-[var(--text-secondary)] sm:grid-cols-4">
        <span>Processed {totals.fetched}{total ? ` of ${total}` : ""}</span>
        <span>{analyzing ? `Analyzed ${totals.analyzed}` : `Imported ${totals.imported}`}</span>
        <span>Skipped {totals.skipped}</span><span>Failed {totals.failed}</span>
      </div>
      {total > 0 && <progress className="mt-2 w-full accent-emerald-700" aria-label="Analysis progress"
        max={total} value={totals.fetched} />}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {active ? <button type="button" className={button} onClick={() => void s.pause()}>Pause</button>
          : <button type="button" className={button} onClick={() => void s.runBatch(job)}>Resume</button>}
        <button type="button" className={button} onClick={() => void s.cancelJob()}>Cancel</button>
        {active && <span className="text-xs text-[var(--text-secondary)]">Keep this tab open. Pausing waits for the current game to finish.</span>}
      </div>
    </div>
  );
}

function ImportGames({ stats: s, openSettings }: { stats: Stats; openSettings: () => void }) {
  return (
    <section aria-labelledby="import-games" className="rounded-lg border border-[var(--border-subtle)] p-3">
      <h2 id="import-games" className="text-sm font-semibold">1. Import games</h2>
      <p className="mt-1 text-xs leading-relaxed text-[var(--text-secondary)]">
        Saves every standard game from your accounts without analyzing it. The filters above do not apply.
        Lichess games download directly to your browser.{" "}
        <button type="button" onClick={openSettings} className="font-semibold underline">Linked accounts</button>
      </p>
      <fieldset disabled={s.busy} className="mt-3 grid min-w-0 gap-3 sm:grid-cols-2 xl:grid-cols-3">
        <label className={label}>Accounts
          <select name="importScope" className={control} value={s.scope} onChange={e => s.setScope(e.target.value as PlatformScope)}>
            <option value="combined">Chess.com and Lichess</option>
            <option value="chesscom">Chess.com only</option>
            <option value="lichess">Lichess only</option>
          </select>
        </label>
        {s.scope !== "lichess" && (
          <label className={label}>Chess.com username
            <input name="chessComUser" className={control} autoComplete="off" value={s.chesscomUser}
              onChange={e => s.setChesscomUser(e.target.value)} />
          </label>
        )}
        {s.scope !== "chesscom" && (
          <label className={label}>Lichess username
            <input name="lichessUser" className={control} autoComplete="off" value={s.lichessUser}
              onChange={e => s.setLichessUser(e.target.value)} />
          </label>
        )}
      </fieldset>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className={primary} disabled={!s.canImport} onClick={() => void s.runImport()}>
          {s.importing ? <><Loader2 size={16} className="animate-spin" />Importing…</> : "Import all games"}
        </button>
        {s.importing && <button type="button" className={button} onClick={() => void s.cancelJob()}>Stop</button>}
      </div>
      <div aria-live="polite" className="mt-2 text-xs leading-relaxed text-[var(--text-secondary)]">
        {!s.hasUsername && <p>Enter a public username to import its games.</p>}
        {PLATFORMS.map(([source, name]) => {
          const status = s.statuses.find(item => item.source === source);
          const totals = s.imported[source];
          if (!status && !totals) return null;
          return <p key={source} className="tabular-nums">
            {name}{status && ` · ${status.message}`}
            {totals && ` · ${totals.imported} imported · ${totals.skipped} already saved or unsupported · ${totals.failed} failed`}
          </p>;
        })}
        {s.importing && <p>Keep this tab open. Importing again skips games you already have.</p>}
        {s.importError && <p role="alert" className="text-rose-800 dark:text-rose-300">{s.importError}</p>}
      </div>
    </section>
  );
}

function AnalyzeGames({ stats: s }: { stats: Stats }) {
  const { analysisMode, batchRunning, estimate, progress, result, saved, selected, spend } = s;
  const provider = s.provider === "openai" ? "OpenAI API" : "Gemini";
  const cost = analysisMode === "local" ? "$0"
    : estimate ? `${formatCost(estimate.min_cost_usd)}–${formatCost(estimate.max_cost_usd)} est.` : "estimating cost…";
  return (
    <section aria-labelledby="analyze-games" className="rounded-lg border border-[var(--border-subtle)] p-3">
      <h2 id="analyze-games" className="text-sm font-semibold">2. {ANALYZE_ACTION_LABEL} saved games</h2>
      <p className="mt-1 text-xs leading-relaxed text-[var(--text-secondary)]">
        Uses the platform, dates and time controls above, newest first.
      </p>
      <fieldset disabled={s.busy} className="mt-3 grid min-w-0 gap-3 sm:grid-cols-2 xl:grid-cols-3">
        <label className={label}>Games to analyze
          <select name="analysisCount" className={control} value={s.preset} onChange={e => s.setPreset(e.target.value)}>
            {[10, 25, 50, 100, 200].map(n => <option key={n}>{n}</option>)}
            <option value="custom">Custom</option>
            <option value="all">All games</option>
          </select>
        </label>
        {s.preset === "custom" && <label className={label}>Custom game count
          <input className={control} inputMode="numeric" value={s.custom} aria-invalid={s.count === 0}
            onChange={e => s.setCustom(e.target.value)} />
          {s.count === 0 && <span role="alert">Enter a positive whole number.</span>}
        </label>}
        <label className={label}>Analysis mode
          <select name="analysisMode" className={control} value={analysisMode} onChange={e => s.setAnalysisMode(e.target.value as AnalysisMode)}>
            <option value="local">Local engine · $0</option>
            <option value="ai" disabled={s.bulk}>{provider} · {s.model === "smart_hybrid" ? "Smart Hybrid" : s.model}</option>
          </select>
        </label>
      </fieldset>
      {s.bulk && <p className="mt-2 text-xs text-[var(--text-secondary)]">More than 200 games use local analysis at $0.</p>}
      {analysisMode === "ai" && (
        <p className="mt-2 text-xs text-[var(--text-secondary)]">
          {!spend.connected ? `Set up a ${provider} key in the wallet to begin.`
            : s.atCap ? "Your spending cap has been reached."
            : "The provider charges for explanations. Set credit limits with the provider before starting."}
        </p>
      )}
      <div className="mt-3">
        <button type="button" className={primary} disabled={!s.canAnalyze} onClick={() => void s.runBatch()}>
          {ANALYZE_ACTION_LABEL} {selected > 0 && `${selected} `}{selected === 1 ? "game" : "games"}{selected > 0 && ` · ${cost}`}
        </button>
      </div>
      <div aria-live="polite" className="mt-2 text-xs leading-relaxed text-[var(--text-secondary)]">
        {saved && <p>{saved.matching} saved {saved.matching === 1 ? "game matches" : "games match"} · {saved.unanalyzed} not analyzed yet</p>}
        {analysisMode === "ai" && estimate && (
          <p>Estimated {estimate.expected_moments_per_game} decisions per game. {estimate.tooltip}</p>
        )}
        {s.counts && !s.job && !batchRunning && !s.batchError && (
          <p className="font-semibold text-emerald-800 dark:text-emerald-300">
            Complete · {s.counts.imported > 0 && `${s.counts.imported} imported · `}{s.counts.analyzed} analyzed · {s.counts.skipped} skipped · {s.counts.failed} failed
          </p>
        )}
        {batchRunning && !s.job && (
          <div className="space-y-1">
            {progress && progress.stage !== "fetching" ? (
              <>
                <p>{progress.completed} of {progress.total} processed · {progress.current_game_label}</p>
                <progress className="w-full accent-emerald-700" aria-label="Analysis progress" max={100} value={progress.percent} />
              </>
            ) : <p>Reading the selected games…</p>}
            <p>Keep this tab open while the server finishes.</p>
          </div>
        )}
        {result && <p className="font-semibold text-emerald-800 dark:text-emerald-300">
          {result.analyzed_count} analyzed · {result.skipped_count} skipped · {result.drills_enqueued} puzzles added
        </p>}
        {s.batchError && <p role="alert" className="text-rose-800 dark:text-rose-300">{s.batchError}</p>}
      </div>
    </section>
  );
}

function Archive({ stats: s, openSettings }: { stats: Stats; openSettings: () => void }) {
  return (
    <details className="group rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-3 open:pb-3 sm:px-4">
      <summary className="flex min-h-11 cursor-pointer list-none flex-wrap items-center justify-between gap-x-3 gap-y-1 rounded-lg py-2 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-600 dark:focus-visible:outline-sky-400">
        <span className="inline-flex items-center gap-2">
          <ChevronDown size={16} className="shrink-0 motion-safe:transition-transform group-open:rotate-180" />
          Import and analyze public games
        </span>
        <span className="pl-6 text-xs font-normal text-[var(--text-secondary)] sm:pl-0">
          {s.batchRunning || s.importing || s.job?.running ? "In progress" : s.job ? "Paused"
            : s.saved ? `${s.saved.unanalyzed} not analyzed` : ""}
        </span>
      </summary>
      {!s.importing && <JobControls stats={s} />}
      <div className="mt-2 grid gap-3 lg:grid-cols-2">
        <ImportGames stats={s} openSettings={openSettings} />
        <AnalyzeGames stats={s} />
      </div>
    </details>
  );
}

export function StatsControls({ stats: s, openSettings }: { stats: Stats; openSettings: () => void }) {
  return (
    <section aria-label="Stats filters" className="space-y-2">
      <fieldset disabled={s.batchRunning} className="grid min-w-0 gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-3 xl:grid-cols-[minmax(0,1fr)_auto]">
        <div className="min-w-0">
          <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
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
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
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
        </div>
        <div className="flex flex-wrap items-center gap-2 xl:max-w-112 xl:self-start xl:pt-5" role="group" aria-label="Time controls">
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
