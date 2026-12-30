/** Board-free Play AI menu: pure-engine bots or an AI coach. Nothing is sent to a provider here. */
import { useEffect, useId, useState } from "react";
import { AlertTriangle, ArrowRight, Bot, CheckCircle2, ChevronDown, Cpu, Loader2, MessageCircle, Swords } from "lucide-react";
import { fetchPricingCatalog, startSparring } from "../api/client";
import { PLAY_AI_NAV_LABEL } from "../config/brand";
import { evaluateHeavyTierWarning, getStockfishTierLabel } from "../engines/browserEngineController";
import { useEnginePreferences } from "../engines/useBrowserEngines";
import { DEFAULT_TOKEN_CAP, type CoachSettings } from "../sparring/coachSettings";
import { computeLocalOpponentMove } from "../sparring/localOpponent";
import { MatchOptions } from "../sparring/MatchOptions";
import { clampElo } from "../sparring/position";
import type { CoachRegistryEntry, PricingModelInfo, SavedMatch, Side } from "../types/api";
import type { ByokWalletState } from "../utils/byokWallet";
import { CoachAiSettings } from "./CoachAiSettings";

interface LobbyProps {
  coaches: CoachRegistryEntry[];
  saved: SavedMatch | null;
  defaultElo: number;
  wallet: ByokWalletState;
  connected: boolean;
  playMatch: (match: SavedMatch) => void;
}

type Mode = "bot" | "ai_coach";

const MODES = [
  { mode: "bot" as const, title: "Play Bots", Icon: Bot,
    text: "Pure chess-engine play. No AI tokens are used." },
  { mode: "ai_coach" as const, title: "Play AI", Icon: MessageCircle,
    text: "Spar with an AI coach that can talk with you using your own API key." },
];

export function PlayAILobby({ coaches, saved, defaultElo, wallet, connected, playMatch }: LobbyProps) {
  const previous = coaches.find(c => c.id === saved?.settings.coach_id && c.status === "active");
  const [mode, setMode] = useState<Mode | null>(null);
  const [picked, setPicked] = useState<Partial<Record<Mode, string>>>(
    previous ? { [previous.category]: previous.id } : {},
  );
  const inMode = coaches.filter(c => c.category === mode);
  const active = inMode.filter(c => c.status === "active");
  const coach = active.find(c => c.id === (mode && picked[mode])) ?? active[0];
  const [committedElo, setCommittedElo] = useState(clampElo(saved?.settings.bot_elo ?? defaultElo));
  const [eloDraft, setEloDraft] = useState(String(committedElo));
  const elo = eloDraft.trim() === "" ? committedElo : clampElo(Number(eloDraft));
  const eloId = useId();
  const [side, setSide] = useState<Side>(saved?.settings.user_color ?? "white");
  const { prefs: enginePrefs, quota: engineQuota, resolvedStockfishTierId, updatePrefs: updateEnginePrefs } =
    useEnginePreferences();
  const [targetOpenings, setTargetOpenings] = useState(saved?.settings.target_weakest_openings ?? false);
  const [liveTakeBack, setLiveTakeBack] = useState(saved?.settings.live_take_back_coach ?? true);
  const [ai, setAi] = useState<CoachSettings>({
    zeroPersonality: false,
    speakToMe: saved?.settings.speak_to_me ?? false,
    tokenCap: saved?.settings.token_cap || DEFAULT_TOKEN_CAP,
    contextWindow: saved?.settings.context_window_tokens ?? null,
  });
  const [models, setModels] = useState<PricingModelInfo[]>([]);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    // Prices only feed the cost hint, so a failure leaves the control usable without it.
    fetchPricingCatalog(controller.signal).then(catalog => setModels(catalog.models)).catch(() => setModels([]));
    return () => controller.abort();
  }, []);

  const warning = evaluateHeavyTierWarning(resolvedStockfishTierId, enginePrefs.allowHeavyDownloads, engineQuota);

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
    const talking = coach.category === "ai_coach" && !ai.zeroPersonality;
    const baseSettings = {
      save_match: true,
      coach_id: coach.id,
      user_color: side,
      bot_elo: elo,
      target_weakest_openings: targetOpenings,
      live_take_back_coach: liveTakeBack,
      zero_personality: !talking,
      speak_to_me: talking && ai.speakToMe,
      token_cap: ai.tokenCap,
      context_window_tokens: ai.contextWindow,
    };
    try {
      let position = await startSparring({ ...baseSettings, defer_bot_move: true });
      if (position.awaiting_client_reply) {
        const reply = await computeLocalOpponentMove({ fen: position.fen, botElo: elo, prefs: enginePrefs });
        position = await startSparring({ ...baseSettings, bot_move_uci: reply.moveUci, bot_move_source: reply.source });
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
            Choose how to play. Moves and take-back hints come from local engines.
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
          {MODES.map(({ mode: value, title, Icon, text }) => (
            <button key={value} type="button" aria-expanded={mode === value} disabled={starting}
              onClick={() => {
                setMode(mode === value ? null : value);
                setLiveTakeBack(value === "ai_coach");
                setError(null);
              }}
              className={`flex min-w-0 items-start gap-3 rounded-2xl border p-4 text-left sm:p-6 ${mode === value
                ? "border-emerald-700 bg-emerald-100 text-emerald-900 dark:border-emerald-400 dark:bg-emerald-500/15 dark:text-emerald-200"
                : "border-line bg-surface hover:bg-elevated"}`}>
              <Icon aria-hidden="true" className="h-7 w-7 shrink-0" />
              <span className="flex-1">
                <span className="block text-lg font-semibold">{title}</span>
                <span className="block text-sm">{text}</span>
              </span>
              <ChevronDown aria-hidden="true" className={`h-5 w-5 shrink-0 ${mode === value ? "rotate-180" : ""}`} />
            </button>
          ))}
        </div>
        {mode && coach && (
          <div className="space-y-5 rounded-2xl border border-line bg-surface p-4 sm:p-6">
            <div>
              <h2 className="mb-3 text-lg font-semibold">{mode === "bot" ? "Choose a bot" : "Coach gallery"}</h2>
              <div className="grid gap-3 sm:grid-cols-2">
                {inMode.map(entry => {
                  const soon = entry.status !== "active";
                  const chosen = coach.id === entry.id;
                  return (
                    <button key={entry.id} type="button" aria-pressed={chosen} disabled={starting || soon}
                      onClick={() => {
                        setPicked({ ...picked, [mode]: entry.id });
                        commitElo(entry.engine_config.default_elo);
                      }}
                      className={`flex min-w-0 items-center gap-3 rounded-xl border p-3 text-left disabled:cursor-not-allowed ${chosen
                        ? "border-emerald-700 bg-emerald-100 text-emerald-900 dark:border-emerald-400 dark:bg-emerald-500/15 dark:text-emerald-200"
                        : "border-line bg-elevated"} ${soon ? "border-dashed text-ink-secondary" : ""}`}>
                      <img src={entry.avatar_url} alt="" className="h-12 w-12 rounded-xl" />
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-1.5 text-sm font-bold">
                          {entry.name}
                          {entry.is_ai_persona && <span className="rounded border border-current px-1 text-[10px] font-bold">AI</span>}
                        </span>
                        <span className="block text-xs">{entry.tagline}</span>
                      </span>
                      {chosen && <CheckCircle2 className="h-5 w-5 shrink-0" />}
                    </button>
                  );
                })}
              </div>
            </div>
            <div className="grid gap-5 md:grid-cols-2">
              <div className="space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-lg font-semibold">Bot settings</h2>
                  <label className="text-sm">Play as{" "}
                    <select name="playSide" value={side} onChange={event => setSide(event.target.value as Side)}
                      disabled={starting} className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] p-2">
                      <option value="white">White</option><option value="black">Black</option>
                    </select>
                  </label>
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
                <p className="flex flex-wrap items-center gap-2 text-sm">
                  <Cpu className="h-4 w-4 shrink-0" />
                  <span className="font-semibold">Reply engine</span>
                  <span className="text-[var(--text-secondary)]">{getStockfishTierLabel(resolvedStockfishTierId)}, on this device</span>
                </p>
                {warning && (
                  <div className="space-y-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300">
                    <div className="flex items-start gap-1.5">
                      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <span>{warning.message}</span>
                    </div>
                    {warning.requiresOptIn && (
                      <button type="button" onClick={() => updateEnginePrefs({ allowHeavyDownloads: true })}
                        className="inline-flex min-h-7 items-center rounded-md bg-blue-700 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-blue-800 dark:bg-blue-600 dark:hover:bg-blue-500">
                        Allow &gt;25 MB Downloads
                      </button>
                    )}
                  </div>
                )}
              </div>
              {mode === "ai_coach" && (
                <div className="space-y-3">
                  <h2 className="text-lg font-semibold">AI settings</h2>
                  <CoachAiSettings coach={coach} settings={ai} onChange={setAi} wallet={wallet}
                    connected={connected} models={models} disabled={starting} />
                </div>
              )}
            </div>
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
        )}
      </div>
    </section>
  );
}
