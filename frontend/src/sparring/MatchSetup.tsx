/** Play AI pre-match setup (opponent, color, Elo slider, training goals) and saved-match resume prompt; zero AI tokens. */
import { useState } from "react";
import { ArrowRight, CheckCircle2, Loader2, Swords } from "lucide-react";
import { startSparring } from "../api/client";
import { PLAY_AI_NAV_LABEL } from "../config/brand";
import type { CoachRegistryEntry, SavedMatch, Side } from "../types/api";
import { MatchOptions } from "./MatchOptions";
import { clampElo } from "./position";

interface SetupProps {
  coaches: CoachRegistryEntry[];
  saved: SavedMatch | null;
  defaultElo: number;
  playMatch: (match: SavedMatch) => void;
}

const panel = "rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4 sm:p-6";

export function MatchSetup({ coaches, saved, defaultElo, playMatch }: SetupProps) {
  const previous = coaches.find(c => c.id === saved?.settings.coach_id);
  const [selected, select] = useState(previous?.id ?? coaches.find(c => c.category === "bot")?.id);
  const coach = coaches.find(c => c.id === selected) ?? coaches[0];
  const [elo, setElo] = useState(clampElo(saved?.settings.bot_elo ?? defaultElo));
  const [side, setSide] = useState<Side>(saved?.settings.user_color ?? "white");
  const [targetOpenings, setTargetOpenings] = useState(saved?.settings.target_weakest_openings ?? false);
  const [liveTakeBack, setLiveTakeBack] = useState(saved?.settings.live_take_back_coach ?? true);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function start() {
    if (starting || !coach) return;
    setStarting(true);
    setError(null);
    const settings = {
      save_match: true,
      coach_id: coach.id,
      user_color: side,
      bot_elo: elo,
      target_weakest_openings: targetOpenings,
      live_take_back_coach: liveTakeBack,
      zero_personality: true,
      token_cap: 0,
    };
    try {
      const position = await startSparring(settings);
      playMatch({ session_id: position.session_id, revision: 0, settings, position });
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "The match could not be started.");
    } finally {
      setStarting(false);
    }
  }

  return (
    <section className="flex-1 overflow-y-auto p-4 sm:p-7" aria-label={PLAY_AI_NAV_LABEL}>
      <div className="mx-auto max-w-4xl space-y-5">
        <header>
          <h1 className="flex items-center gap-2 text-2xl font-bold">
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
        <div className="grid gap-4 xl:grid-cols-2">
          <section className={panel}>
            <h2 className="mb-4 text-lg font-semibold">Opponent</h2>
            <div className="grid gap-3">
              {coaches.map(entry => {
                const active = coach.id === entry.id;
                return (
                  <button key={entry.id} type="button" aria-pressed={active} disabled={starting}
                    onClick={() => {
                      select(entry.id);
                      setElo(clampElo(entry.engine_config.default_elo));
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
              {coach.engine_config.engine_type === "maia"
                ? "Maia-3 plays when available. Stockfish steps in if Maia-3 is unavailable."
                : "Stockfish plays at a limited strength."} The board shows which engine played each reply.
              {" "}Elo is a target. Live coaching uses verified chess facts without character dialogue.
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
            <label className="block text-sm">
              <span className="flex justify-between font-semibold">Opponent Elo <output>{elo}</output></span>
              <input className="mt-2 block w-full" type="range" name="opponentElo" min={600} max={2400} step={100}
                value={elo} onChange={event => setElo(Number(event.target.value))} disabled={starting} />
              <span className="flex justify-between text-xs text-[var(--text-secondary)]"><span>600</span><span>2400</span></span>
            </label>
            <MatchOptions {...{ liveTakeBack, setLiveTakeBack, targetOpenings, setTargetOpenings }} disabled={starting} />
            {error && <p role="alert" className="text-sm text-rose-900 dark:text-rose-300">{error}</p>}
            <div>
              <button type="button" onClick={() => void start()} disabled={starting}
                className="flex min-h-11 w-full items-center justify-center gap-2 rounded-xl bg-emerald-800 px-4 text-sm font-bold text-white transition hover:bg-emerald-900 disabled:opacity-60 dark:bg-emerald-400 dark:text-slate-950 dark:hover:bg-emerald-300">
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
