/** Play AI pre-match setup (opponent, color, Elo slider, training goals) and saved-match resume prompt; zero AI tokens. */
import { useId, useState } from "react";
import { AlertTriangle, ArrowRight, Bot, CheckCircle2, Cpu, Loader2, Swords } from "lucide-react";
import { startSparring } from "../api/client";
import { PLAY_AI_NAV_LABEL } from "../config/brand";
import {
  evaluateHeavyTierWarning,
  getMaia3TierLabel,
  getStockfishTierLabel,
} from "../engines/browserEngineController";
import { useEnginePreferences } from "../engines/useBrowserEngines";
import type { CoachRegistryEntry, SavedMatch, Side, SparringEngineChoice } from "../types/api";
import { computeLocalOpponentMove } from "./localOpponent";
import { MatchOptions } from "./MatchOptions";
import { clampElo } from "./position";

interface SetupProps {
  coaches: CoachRegistryEntry[];
  saved: SavedMatch | null;
  defaultElo: number;
  playMatch: (match: SavedMatch) => void;
}

const panel = "min-w-0 rounded-2xl border border-line bg-surface p-4 sm:p-6";

export function MatchSetup({ coaches, saved, defaultElo, playMatch }: SetupProps) {
  const previous = coaches.find(c => c.id === saved?.settings.coach_id);
  const [selected, select] = useState(previous?.id ?? coaches.find(c => c.category === "bot")?.id);
  const coach = coaches.find(c => c.id === selected) ?? coaches[0];
  const [committedElo, setCommittedElo] = useState(clampElo(saved?.settings.bot_elo ?? defaultElo));
  const [eloDraft, setEloDraft] = useState(String(committedElo));
  const elo = eloDraft.trim() === "" ? committedElo : clampElo(Number(eloDraft));
  const eloId = useId();
  const [side, setSide] = useState<Side>(saved?.settings.user_color ?? "white");
  const {
    prefs: enginePrefs,
    quota: engineQuota,
    resolvedStockfishTierId,
    resolvedMaia3TierId,
    updatePrefs: updateEnginePrefs,
  } = useEnginePreferences();
  const [engineChoice, setEngineChoice] = useState<SparringEngineChoice>(
    saved?.settings.engine_choice ?? enginePrefs.sparringEngine,
  );
  const [targetOpenings, setTargetOpenings] = useState(saved?.settings.target_weakest_openings ?? false);
  const [liveTakeBack, setLiveTakeBack] = useState(saved?.settings.live_take_back_coach ?? true);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const activeTierId = engineChoice === "maia3" ? resolvedMaia3TierId : resolvedStockfishTierId;
  const activeWarning = evaluateHeavyTierWarning(
    activeTierId,
    enginePrefs.allowHeavyDownloads,
    engineQuota,
  );

  function commitElo(value: number) {
    const clamped = clampElo(value);
    setCommittedElo(clamped);
    setEloDraft(String(clamped));
  }

  async function start() {
    if (starting || !coach) return;
    commitElo(elo);
    setStarting(true);
    setError(null);
    updateEnginePrefs({ sparringEngine: engineChoice });
    const baseSettings = {
      save_match: true,
      coach_id: coach.id,
      user_color: side,
      bot_elo: elo,
      target_weakest_openings: targetOpenings,
      live_take_back_coach: liveTakeBack,
      zero_personality: true,
      token_cap: 0,
      engine_choice: engineChoice,
    };
    try {
      let position = await startSparring({ ...baseSettings, defer_bot_move: true });
      if (position.awaiting_client_reply) {
        const localReply = await computeLocalOpponentMove({
          engineChoice,
          fen: position.fen,
          movesUci: position.moves_uci,
          botElo: elo,
          userElo: defaultElo,
          coach,
          prefs: enginePrefs,
        });
        position = await startSparring({
          ...baseSettings,
          bot_move_uci: localReply.moveUci,
          bot_move_source: localReply.source,
        });
      }
      playMatch({ session_id: position.session_id, revision: 0, settings: baseSettings, position });
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "The match could not be started.");
    } finally {
      setStarting(false);
    }
  }

  return (
    <section className="min-w-0 flex-1 overflow-y-auto p-4 sm:p-7" aria-label={PLAY_AI_NAV_LABEL}>
      <div className="mx-auto max-w-5xl space-y-5">
        <header className="mx-auto max-w-lg text-center">
          <h1 className="flex items-center justify-center gap-2 text-2xl font-bold">
            <Swords className="h-6 w-6 text-emerald-800 dark:text-emerald-400" /> {PLAY_AI_NAV_LABEL}
          </h1>
          <p className="mt-1 text-sm text-[var(--text-secondary)]">
            Choose an opponent and a training goal. Moves and hints use local engines and no AI tokens.
          </p>
        </header>
        {saved && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-400 bg-emerald-100 p-4 text-sm text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-200">
            <div>
              <p className="font-bold">{saved.position.game_over ? "Last result · " + saved.position.result : "Match in progress"}</p>
              <p className="mt-1 text-xs">{previous?.name ?? "Opponent unavailable"} · {saved.settings.bot_elo} Elo · Playing as {saved.settings.user_color} · {saved.position.moves_uci.length} plies</p>
            </div>
            {previous && (
              <button type="button" disabled={starting} onClick={() => playMatch(saved)}
                className="inline-flex min-h-10 items-center gap-1 rounded-lg border border-emerald-600 px-3 font-semibold hover:underline disabled:opacity-50">
                {saved.position.game_over ? "View result" : "Resume match"} <ArrowRight className="h-4 w-4" />
              </button>
            )}
          </div>
        )}
        <div className="grid gap-4 md:grid-cols-2">
          <section className={panel}>
            <h2 className="mb-4 text-lg font-semibold">Opponent</h2>
            <div className="grid gap-3">
              {coaches.map(entry => {
                const active = coach.id === entry.id;
                return (
                  <button key={entry.id} type="button" aria-pressed={active} disabled={starting}
                    onClick={() => {
                      select(entry.id);
                      commitElo(entry.engine_config.default_elo);
                      setLiveTakeBack(entry.category === "ai_coach");
                    }}
                    className={`flex min-w-0 items-center gap-3 rounded-xl border p-3 text-left transition ${active
                      ? "border-emerald-600 bg-emerald-100 text-emerald-900 dark:border-emerald-400 dark:bg-emerald-500/15 dark:text-emerald-200"
                      : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)]"}`}>
                    <img src={entry.avatar_url} alt="" className="h-12 w-12 rounded-xl" />
                    <span className="flex-1">
                      <span className="block text-sm font-bold">{entry.name}</span>
                      <span className="block text-xs">{entry.tagline}</span>
                    </span>
                    {active && <CheckCircle2 className="h-5 w-5 shrink-0" />}
                  </button>
                );
              })}
            </div>
            <p className="mt-4 text-xs leading-relaxed text-[var(--text-secondary)]">
              Opponent replies run strictly on this device using whichever engine you choose
              (Maia-3 or Stockfish 19). The board shows which engine played each reply.
              {" "}Elo is a target. Server Stockfish is only used for optional take-back checks.
            </p>
          </section>
          <div className={panel + " space-y-5"}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-lg font-semibold">Match settings</h2>
              <label className="text-sm">Play as{" "}
                <select name="playSide" value={side} onChange={event => setSide(event.target.value as Side)}
                  disabled={starting} className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] p-2">
                  <option value="white">White</option><option value="black">Black</option>
                </select>
              </label>
            </div>
            <div className="space-y-1.5">
              <span className="block text-sm font-semibold">Reply engine (on-device)</span>
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  aria-pressed={engineChoice === "maia3"}
                  data-testid="select-sparring-maia3"
                  disabled={starting}
                  onClick={() => {
                    setEngineChoice("maia3");
                    updateEnginePrefs({ sparringEngine: "maia3" });
                  }}
                  className={`flex items-center gap-2 rounded-xl border px-3 py-2 text-left text-xs font-semibold transition ${
                    engineChoice === "maia3"
                      ? "border-sky-500 bg-sky-100 text-sky-900 dark:border-sky-400 dark:bg-sky-500/20 dark:text-sky-200"
                      : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)]"
                  }`}
                >
                  <Bot className="h-4 w-4 shrink-0" />
                  <span className="min-w-0">
                    <span className="block truncate">Maia-3</span>
                    <span className="block truncate text-[10px] font-normal opacity-85">
                      {getMaia3TierLabel(resolvedMaia3TierId)}
                    </span>
                  </span>
                </button>
                <button
                  type="button"
                  aria-pressed={engineChoice === "stockfish_local"}
                  data-testid="select-sparring-stockfish"
                  disabled={starting}
                  onClick={() => {
                    setEngineChoice("stockfish_local");
                    updateEnginePrefs({ sparringEngine: "stockfish_local" });
                  }}
                  className={`flex items-center gap-2 rounded-xl border px-3 py-2 text-left text-xs font-semibold transition ${
                    engineChoice === "stockfish_local"
                      ? "border-emerald-500 bg-emerald-100 text-emerald-900 dark:border-emerald-400 dark:bg-emerald-500/20 dark:text-emerald-200"
                      : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)]"
                  }`}
                >
                  <Cpu className="h-4 w-4 shrink-0" />
                  <span className="min-w-0">
                    <span className="block truncate">Stockfish 19</span>
                    <span className="block truncate text-[10px] font-normal opacity-85">
                      {getStockfishTierLabel(resolvedStockfishTierId)}
                    </span>
                  </span>
                </button>
              </div>
              {activeWarning && (
                <div className="space-y-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300">
                  <div className="flex items-start gap-1.5">
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>{activeWarning.message}</span>
                  </div>
                  {activeWarning.requiresOptIn && (
                    <button
                      type="button"
                      onClick={() => updateEnginePrefs({ allowHeavyDownloads: true })}
                      className="inline-flex min-h-7 items-center rounded-md bg-blue-700 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-blue-800 dark:bg-blue-600 dark:hover:bg-blue-500"
                    >
                      Allow &gt;25 MB Downloads
                    </button>
                  )}
                </div>
              )}
            </div>
            <div className="rounded-xl border border-line bg-elevated p-3 text-sm">
              <div className="flex items-center justify-between gap-2">
                <label htmlFor={`${eloId}-slider`} className="font-semibold">Opponent Elo</label>
                <label htmlFor={`${eloId}-number`} className="sr-only">Opponent Elo value</label>
                <input id={`${eloId}-number`} className="min-h-9 w-24 rounded-lg border border-line-strong bg-surface px-2 tabular-nums"
                  type="number" inputMode="numeric" min={600} max={2400} step={100}
                  value={eloDraft} onChange={event => setEloDraft(event.target.value)}
                  onBlur={() => commitElo(elo)} onKeyDown={event => {
                    if (event.key === "Enter") commitElo(elo);
                  }} disabled={starting} />
              </div>
              <input id={`${eloId}-slider`} className="mt-2 block w-full accent-action" type="range" name="opponentElo" min={600} max={2400} step={100}
                value={elo} onChange={event => commitElo(Number(event.target.value))} disabled={starting} />
              <div className="flex justify-between text-xs tabular-nums text-ink-secondary"><span>600</span><span>2400</span></div>
            </div>
            <MatchOptions {...{ liveTakeBack, setLiveTakeBack, targetOpenings, setTargetOpenings }} disabled={starting} />
            {error && <p role="alert" className="text-sm text-rose-900 dark:text-rose-300">{error}</p>}
            <div>
              <button type="button" onClick={() => void start()} disabled={starting}
                className="flex min-h-11 w-full items-center justify-center gap-2 rounded-xl bg-success px-4 text-sm font-bold text-success-ink transition hover:brightness-95 disabled:opacity-60">
                {starting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Swords className="h-4 w-4" />}
                {starting ? "Starting…" : saved ? "Start new match" : "Start Match"}
              </button>
              <p className="mt-2 text-xs leading-relaxed text-[var(--text-secondary)]">
                {saved ? "Starting a new match replaces this saved board." : "Each completed turn saves automatically."}
                {" "}Only finished games you choose to analyze enter your library.
              </p>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
