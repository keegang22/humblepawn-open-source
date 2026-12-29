/** Grounded coaching sidebar: verification badge, clickable cited variations, Active Recall prompt, Maia-3 trap pills, and 4-part card. */
import {
  AlertTriangle,
  Brain,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Compass,
  Eye,
  Flame,
  HelpCircle,
  Loader2,
  Play,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Swords,
  Target,
  UserCheck,
} from "lucide-react";
import type {
  BoardStateRef,
  CitedVariation,
  CoachingExplanation,
  CoachingVariationOrigin,
  CriticalMomentRecord,
  GameDetailResponse,
} from "../types/api";
import {
  MOVE_LABEL_META,
  formatFallbackReason,
  formatWinPct,
  type ActiveRecallAttempt,
  type VariationPlaybackState,
} from "../utils/chessHelpers";
import { getMaia3TierLabel } from "../engines/browserEngineController";
import type { Maia3TierId } from "../engines/manifest";
import { getAnalyzedPly } from "../analysis/moveCoaching";
import { EngineEvidenceDetails, type EngineEvidence } from "../analysis/engineEvidence";

export function VerificationBadge({
  explanation,
  onRetry,
  isLoading,
}: {
  explanation: CoachingExplanation;
  onRetry?: () => void;
  isLoading?: boolean;
}) {
  const isVerified =
    explanation.explanation_outcome === "llm_verified" ||
    explanation.explanation_outcome === "llm_retry_verified";

  if (isVerified) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span
          className="inline-flex items-center gap-1.5 rounded-full border border-emerald-400 bg-emerald-100 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300"
          title={`Model: ${explanation.explanation_model} · ${explanation.explanation_reason}`}
        >
          <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
          Verified by Stockfish 19
        </span>
        <div className="flex items-center gap-1.5">
          <span className="rounded border border-sky-400 bg-sky-100 px-1.5 py-0.25 text-[10px] font-bold uppercase text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300">
            AI
          </span>
          <span className="text-[10px] text-slate-600 dark:text-slate-400">
            {explanation.explanation_outcome === "llm_retry_verified"
              ? "Retry verified"
              : explanation.explanation_model}
          </span>
        </div>
      </div>
    );
  }

  const plainReason = formatFallbackReason(explanation.explanation_reason);

  return (
    <div className="space-y-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 dark:border-amber-500/35 dark:bg-amber-500/10">
      <div className="flex items-center justify-between gap-2">
        <span
          className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-amber-900 dark:text-amber-300"
          title={`Outcome: ${explanation.explanation_outcome} · Reason: ${explanation.explanation_reason}`}
        >
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-400" />
          Deterministic Fact Fallback
        </span>
        {onRetry && (
          <button
            type="button"
            disabled={isLoading}
            onClick={onRetry}
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-semibold text-amber-900 hover:bg-amber-200 disabled:opacity-50 dark:text-amber-200 dark:hover:bg-amber-500/20"
            title="Retry generating an AI explanation"
          >
            <RefreshCw className={`h-2.5 w-2.5 ${isLoading ? "animate-spin" : ""}`} />
            Retry
          </button>
        )}
      </div>
      <p className="text-[11px] leading-snug text-amber-900 dark:text-amber-200/90">{plainReason}</p>
      {explanation.explanation_reason &&
        explanation.explanation_reason !== plainReason && (
          <p className="truncate font-mono text-[10px] text-amber-800 dark:text-amber-300/70">
            Reason: {explanation.explanation_reason}
          </p>
        )}
    </div>
  );
}

export function CitedVariationList({
  variations,
  sourceKey,
  variationPlayback,
  onSelectVariationMove,
}: {
  variations: CitedVariation[];
  sourceKey: string;
  variationPlayback: VariationPlaybackState | null;
  onSelectVariationMove: (
    variation: CitedVariation,
    variationIndex: number,
    stepIndex: number,
  ) => void;
}) {
  if (!variations.length) return null;

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between">
        <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
          Verified Lines (click any move)
        </span>
      </div>
      <div className="space-y-1.5">
        {variations.map((variation, varIdx) => {
          if (!variation.moves_san.length) return null;
          const isThisVariation =
            variationPlayback !== null &&
            variationPlayback.sourceKey === sourceKey &&
            variationPlayback.variationIndex === varIdx;

          const purposeMeta =
            variation.purpose === "punishment"
              ? {
                  label: "Punishment",
                  className: "border-rose-400 bg-rose-100 text-rose-900 dark:border-rose-500/35 dark:bg-rose-500/10 dark:text-rose-300",
                  activeBtn: "bg-rose-700 text-white dark:bg-rose-500 dark:text-slate-950 font-bold",
                }
              : variation.purpose === "better_plan"
                ? {
                    label: "Better Plan",
                    className: "border-emerald-400 bg-emerald-100 text-emerald-900 dark:border-emerald-500/35 dark:bg-emerald-500/10 dark:text-emerald-300",
                    activeBtn: "bg-emerald-700 text-white dark:bg-emerald-500 dark:text-slate-950 font-bold",
                  }
                : {
                    label: "Line",
                    className: "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/35 dark:bg-sky-500/10 dark:text-sky-300",
                    activeBtn: "bg-blue-700 text-white dark:bg-sky-500 dark:text-slate-950 font-bold",
                  };

          return (
            <div
              key={`${sourceKey}-var-${varIdx}`}
              className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-2"
            >
              <div className="mb-1.5 flex items-center justify-between gap-2 text-[10px]">
                <span
                  className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-semibold ${purposeMeta.className}`}
                >
                  <Play className="h-2.5 w-2.5" />
                  {purposeMeta.label}
                </span>
                <span className="text-[var(--text-muted)]">
                  Starts {variation.board_state === "before" ? "before move" : "after move"}
                </span>
              </div>
              <div className="flex flex-wrap gap-1">
                {variation.moves_san.map((san, stepIdx) => {
                  const activeStep =
                    isThisVariation && variationPlayback.stepIndex === stepIdx;
                  return (
                    <button
                      key={`${varIdx}-${stepIdx}-${san}`}
                      type="button"
                      onClick={() => onSelectVariationMove(variation, varIdx, stepIdx)}
                      className={`rounded px-1.5 py-0.5 font-mono text-[11px] transition ${
                        activeStep
                          ? purposeMeta.activeBtn
                          : "border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-primary)] hover:border-sky-400/60 hover:bg-[var(--bg-hover)]"
                      }`}
                    >
                      {san}
                    </button>
                  );
                })}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

interface CoachSidebarProps {
  game: GameDetailResponse | null;
  currentPly: number;
  activeMoment: CriticalMomentRecord | null;
  onDeviceMaiaSource?: { tierId: Maia3TierId; provider: "webgpu" | "wasm" } | null;
  activeRecallMode: boolean;
  isRecallLocked: boolean;
  recallNote: string;
  onRecallNoteChange: (value: string) => void;
  onRevealRecall: () => void;
  recallAttempt: ActiveRecallAttempt | null;
  recallViewState: BoardStateRef;
  onToggleRecallViewState: (state: BoardStateRef) => void;
  onAskWhatIfForCandidate: (candidateUci: string, candidateSan: string) => void;
  isExplaining: boolean;
  explainError: string | null;
  ordinaryCoaching: CoachingExplanation | null;
  onExplainMove: (ply: number, forceRefresh?: boolean) => void;
  onSelectPly: (ply: number) => void;
  variationPlayback: VariationPlaybackState | null;
  onSelectVariationMove: (
    moment: CoachingVariationOrigin,
    variation: CitedVariation,
    variationIndex: number,
    stepIndex: number,
  ) => void;
  engine: EngineEvidence | null;
}

const ANALYZE_BUTTON_CLASS = "inline-flex min-h-9 items-center justify-center gap-1.5 rounded-lg bg-blue-700 px-3 py-2 text-xs font-semibold text-white transition hover:bg-blue-800 disabled:opacity-55 dark:bg-blue-600 dark:hover:bg-blue-500";

const GRADE_STYLE: Record<ActiveRecallAttempt["grade"], string> = {
  best: "border-emerald-400 bg-emerald-100 text-emerald-900 dark:border-emerald-500/45 dark:bg-emerald-500/15 dark:text-emerald-300",
  strong: "border-emerald-400 bg-emerald-100 text-emerald-900 dark:border-emerald-500/35 dark:bg-emerald-500/12 dark:text-emerald-300",
  good: "border-teal-400 bg-teal-100 text-teal-900 dark:border-teal-500/35 dark:bg-teal-500/12 dark:text-teal-300",
  inaccuracy: "border-amber-400 bg-amber-100 text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/12 dark:text-amber-300",
  same_as_game: "border-orange-400 bg-orange-100 text-orange-900 dark:border-orange-500/40 dark:bg-orange-500/12 dark:text-orange-300",
  miss: "border-rose-400 bg-rose-100 text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/12 dark:text-rose-300",
  revealed: "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/35 dark:bg-sky-500/12 dark:text-sky-300",
};

export function CoachSidebar({
  game,
  currentPly,
  activeMoment,
  onDeviceMaiaSource = null,
  activeRecallMode,
  isRecallLocked,
  recallNote,
  onRecallNoteChange,
  onRevealRecall,
  recallAttempt,
  recallViewState,
  onToggleRecallViewState,
  onAskWhatIfForCandidate,
  isExplaining,
  explainError,
  ordinaryCoaching,
  onExplainMove,
  onSelectPly,
  variationPlayback,
  onSelectVariationMove,
  engine,
}: CoachSidebarProps) {
  if (!game || !game.is_analyzed) {
    return null;
  }

  const sortedMoments = [...game.critical_moments].sort((a, b) => a.ply - b.ply);
  const prevMoment = [...sortedMoments].reverse().find((m) => m.ply < currentPly) ?? null;
  const nextMoment = sortedMoments.find((m) => m.ply > currentPly) ?? null;

  const keyNavBar = sortedMoments.length > 0 && (
    <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-1.5">
      <div className="flex items-center gap-1.5 text-[11px] font-semibold text-slate-700 dark:text-slate-300">
        <Sparkles className="h-3.5 w-3.5 text-sky-700 dark:text-sky-400" />
        <span>Coach</span>
        {activeMoment && (
          <span className="rounded border border-sky-400 bg-sky-100 px-1 py-0.25 text-[9px] font-bold uppercase text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300">
            AI
          </span>
        )}
        <span className="rounded border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-1.5 py-0.5 text-[10px] font-medium tabular-nums text-slate-600 dark:text-slate-400">
          {sortedMoments.length} key
        </span>
      </div>
      <div className="flex items-center gap-1">
        <button
          type="button"
          disabled={!prevMoment}
          onClick={() => prevMoment && onSelectPly(prevMoment.ply)}
          className="inline-flex h-6 items-center gap-0.5 rounded border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-1.5 text-[10px] font-medium text-[var(--text-secondary)] transition hover:bg-[var(--bg-hover)] disabled:opacity-35"
          title={
            prevMoment
              ? `Jump to previous key moment (ply ${prevMoment.ply})`
              : "No earlier key moment"
          }
        >
          <ChevronLeft className="h-3 w-3" />
          Prev
        </button>
        <button
          type="button"
          disabled={!nextMoment}
          onClick={() => nextMoment && onSelectPly(nextMoment.ply)}
          className="inline-flex h-6 items-center gap-0.5 rounded border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-1.5 text-[10px] font-medium text-[var(--text-secondary)] transition hover:bg-[var(--bg-hover)] disabled:opacity-35"
          title={
            nextMoment
              ? `Jump to next key moment (ply ${nextMoment.ply})`
              : "No later key moment"
          }
        >
          Next
          <ChevronRight className="h-3 w-3" />
        </button>
      </div>
    </div>
  );

  // Non-critical move state: keep it concise and guide user to next critical moment
  if (!activeMoment) {
    const move = getAnalyzedPly(game, currentPly);
    if (move) {
      const origin = { game_id: game.game_id, ply: move.ply, fen_before: move.fen_before, fen_after: move.fen_after };
      const moveNumber = Number(move.fen_before.split(" ").at(-1));
      return (
        <div>
          {keyNavBar}
        <section aria-label="Move coaching" className="m-3 min-w-0 space-y-3 rounded-xl border border-line bg-elevated p-3 text-ink" aria-busy={isExplaining}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold">{moveNumber}{move.mover === "white" ? "." : "..."} {move.played_san}</h2>
            <button type="button" disabled={isExplaining}
              onClick={() => {
                onExplainMove(move.ply, Boolean(ordinaryCoaching));
                engine?.run();
              }}
              className={ANALYZE_BUTTON_CLASS}
            >
              {isExplaining ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
              {isExplaining ? "Analyzing…" : ordinaryCoaching ? "Refresh analysis" : "Analyze with AI"}
            </button>
          </div>
          {explainError && <p role="alert" className="break-words text-sm text-ink">{explainError}</p>}
          {ordinaryCoaching && (
            <div className="min-w-0 space-y-3">
              <p className="break-words text-xs font-semibold text-ink-secondary">
                <ShieldCheck className="mr-1 inline h-4 w-4" aria-hidden="true" />
                {ordinaryCoaching.explanation_outcome === "template_fallback"
                  ? "Verified local evidence · Stockfish 19"
                  : `Verified AI selection · ${ordinaryCoaching.explanation_model}`}
              </p>
              {ordinaryCoaching.explanation_outcome === "template_fallback" && (
                <p className="break-words text-xs text-ink-secondary">
                  {ordinaryCoaching.explanation_reason === "missing_api_key"
                    ? "AI provider unavailable. Showing verified local evidence."
                    : formatFallbackReason(ordinaryCoaching.explanation_reason)}
                </p>
              )}
              <dl className="space-y-2 rounded-lg border border-line bg-surface p-2.5">
                {[
                  ["What the move does", ordinaryCoaching.intent_read],
                  ["Opponent reply", ordinaryCoaching.concrete_punishment],
                  ["Alternatives", ordinaryCoaching.better_plan],
                  ["Consider next", ordinaryCoaching.checklist_question],
                ].map(([label, text]) => (
                  <div key={label}>
                    <dt className="text-xs font-semibold text-ink">{label}</dt>
                    <dd className="break-words text-sm text-ink-secondary">{text}</dd>
                  </div>
                ))}
              </dl>
              <CitedVariationList
                variations={ordinaryCoaching.cited_variations}
                sourceKey={`coaching-${game.game_id}-${move.ply}`}
                variationPlayback={variationPlayback}
                onSelectVariationMove={(line, index, step) => onSelectVariationMove(origin, line, index, step)}
              />
            </div>
          )}
          {engine && <EngineEvidenceDetails engine={engine} />}
        </section>
        </div>
      );
    }
    return (
      <div className="border-t border-[var(--border-subtle)] bg-[var(--bg-panel)]">
        {keyNavBar}
        <div className="p-3 text-xs text-[var(--text-muted)]">
          {sortedMoments.length === 0 ? (
            <p className="text-center">No critical moments flagged in this game.</p>
          ) : (
            <div className="flex items-center justify-between gap-2 rounded-lg border border-dashed border-[var(--border-subtle)] bg-[var(--bg-elevated)]/60 px-3 py-2.5">
              <span>
                {activeRecallMode
                  ? "Jump to a key moment to practice Active Recall."
                  : "Select any highlighted turning point for a grounded coaching card."}
              </span>
              {nextMoment && (
                <button
                  type="button"
                  onClick={() => onSelectPly(nextMoment.ply)}
                  className="shrink-0 rounded-md border border-sky-400 bg-sky-100 px-2.5 py-1 text-[11px] font-semibold text-sky-900 hover:bg-sky-200 dark:border-sky-500/35 dark:bg-sky-500/20 dark:text-sky-300 dark:hover:bg-sky-500/30"
                >
                  Next Key
                </button>
              )}
            </div>
          )}
        </div>
      </div>
    );
  }

  const moveNum = Math.ceil(activeMoment.ply / 2);
  const isWhiteMove = activeMoment.ply % 2 === 1;
  const moveLabel = `${moveNum}${isWhiteMove ? "." : "..."}`;

  // Active Recall Locked View — hide eval, engine arrows, and coaching text
  if (isRecallLocked) {
    return (
      <div className="border-t border-[var(--border-subtle)] bg-[var(--bg-panel)]">
        {keyNavBar}
        <div className="space-y-3 p-3.5">
          <div className="rounded-xl border border-indigo-400 bg-indigo-50 p-3.5 space-y-2.5 dark:border-indigo-500/40 dark:bg-indigo-500/10">
            <div className="flex items-center gap-2 text-xs font-semibold text-indigo-900 dark:text-indigo-300">
              <Brain className="h-4 w-4 text-indigo-700 dark:text-indigo-400" />
              <span>Active Recall · Move {moveNum}</span>
              <span className="ml-auto rounded bg-indigo-100 px-1.5 py-0.5 text-[10px] text-indigo-900 dark:bg-indigo-500/20 dark:text-indigo-300">
                {isWhiteMove ? "White to move" : "Black to move"}
              </span>
            </div>

            <p className="text-xs leading-relaxed text-[var(--text-primary)]">
              Find a better move on the board (and optionally type 1 sentence on
              what you&apos;re watching for).
            </p>

            <textarea
              rows={2}
              name="recallNote"
              aria-label="Plan for this position"
              value={recallNote}
              onChange={(e) => onRecallNoteChange(e.target.value)}
              placeholder="Optional: What threat, target, or plan are you watching for?"
              className="w-full resize-none rounded-lg border border-slate-500 bg-[var(--bg-panel)] px-2.5 py-2 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-indigo-500 focus:outline-none"
            />

            <button
              type="button"
              onClick={onRevealRecall}
              className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg border border-indigo-400 bg-indigo-100 px-3 py-2 text-xs font-semibold text-indigo-900 transition hover:bg-indigo-200 dark:border-indigo-400/50 dark:bg-indigo-500/20 dark:text-indigo-200 dark:hover:bg-indigo-500/30"
            >
              <Eye className="h-3.5 w-3.5" />
              Reveal Answer &amp; Coaching
            </button>
          </div>
        </div>
      </div>
    );
  }

  const labelMeta = MOVE_LABEL_META[activeMoment.label];
  const explanation = activeMoment.coaching;
  const sourceKey = `coaching-${game.game_id}-${activeMoment.ply}`;
  const dossier = activeMoment.dossier;
  const trapScore =
    // Suppress practical-trap pills below a 5% Win% drop to avoid noisy warnings on minor inaccuracies.
    dossier?.practical_trap_score !== null &&
    dossier?.practical_trap_score !== undefined &&
    activeMoment.win_pct_drop >= 5.0
      ? dossier.practical_trap_score
      : null;
  const trapPct = trapScore !== null ? Math.round(trapScore * 100) : null;
  const trapEloLabel = dossier?.user_elo ?? 1500;
  const trapTier =
    trapScore === null
      ? null
      : trapScore >= 0.5
        ? {
            label: "High Practical Danger",
            className: "border-rose-400 bg-rose-100 text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300",
          }
        : trapScore >= 0.2
          ? {
              label: "Moderate Practical Danger",
              className: "border-amber-400 bg-amber-100 text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-300",
            }
          : {
              label: "Low Practical Danger",
              className: "border-emerald-400 bg-emerald-100 text-emerald-900 dark:border-emerald-500/35 dark:bg-emerald-500/12 dark:text-emerald-300",
            };
  const showHumanBestMove = Boolean(
    dossier?.human_best_move_san &&
      dossier.human_best_move_san !== activeMoment.best_san,
  );
  const isUnnaturalEngineBest =
    dossier?.best_move_human_prob !== null &&
    dossier?.best_move_human_prob !== undefined &&
    dossier.best_move_human_prob < 0.1;

  return (
    <div className="border-t border-[var(--border-subtle)] bg-[var(--bg-panel)]">
      {keyNavBar}

      <div className="space-y-3 p-3.5">
        {/* Active Recall Grade Comparison Banner */}
        {recallAttempt && (
          <div
            className={`space-y-2 rounded-xl border p-3 text-xs ${GRADE_STYLE[recallAttempt.grade]}`}
          >
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-1.5 font-semibold">
                <CheckCircle2 className="h-4 w-4 shrink-0" />
                <span>{recallAttempt.headline}</span>
              </div>
              <div className="flex items-center rounded-md border border-current/25 bg-[var(--bg-panel)]/40 p-0.5 text-[10px]">
                <button
                  type="button"
                  onClick={() => onToggleRecallViewState("before")}
                  className={`rounded px-1.5 py-0.5 font-medium transition ${
                    recallViewState === "before"
                      ? "bg-sky-500/30 text-[var(--text-primary)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                  }`}
                >
                  Before
                </button>
                <button
                  type="button"
                  onClick={() => onToggleRecallViewState("after")}
                  className={`rounded px-1.5 py-0.5 font-medium transition ${
                    recallViewState === "after"
                      ? "bg-rose-500/30 text-[var(--text-primary)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                  }`}
                >
                  After ({activeMoment.played_san})
                </button>
              </div>
            </div>

            <p className="leading-snug text-[var(--text-primary)]">
              {recallAttempt.detail}
            </p>

            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[var(--text-secondary)]">
              {recallAttempt.candidateSan && (
                <span>
                  Your pick:{" "}
                  <strong className="font-mono text-[var(--text-primary)]">
                    {recallAttempt.candidateSan}
                  </strong>
                </span>
              )}
              <span>
                Game:{" "}
                <strong className="font-mono text-[var(--text-primary)]">
                  {activeMoment.played_san}
                </strong>
              </span>
              <span>
                Best:{" "}
                <strong className="font-mono text-emerald-800 dark:text-emerald-300">
                  {activeMoment.best_san}
                </strong>
              </span>
            </div>

            {recallAttempt.userNote && (
              <p className="rounded-md bg-[var(--bg-panel)]/50 px-2 py-1 text-[11px] italic text-[var(--text-secondary)]">
                Your note: &ldquo;{recallAttempt.userNote}&rdquo;
              </p>
            )}

            {recallAttempt.candidateUci &&
              recallAttempt.candidateSan &&
              recallAttempt.candidateUci !== activeMoment.best_uci && (
                <button
                  type="button"
                  onClick={() =>
                    onAskWhatIfForCandidate(
                      recallAttempt.candidateUci!,
                      recallAttempt.candidateSan!,
                    )
                  }
                  className="inline-flex items-center gap-1 rounded-md border border-current/35 bg-[var(--bg-panel)]/50 px-2 py-1 text-[10px] font-semibold text-[var(--text-primary)] transition hover:bg-[var(--bg-panel)]/80"
                >
                  <HelpCircle className="h-3 w-3" />
                  Ask What-If about {recallAttempt.candidateSan}
                </button>
              )}
          </div>
        )}

        {/* Critical Moment Header Strip */}
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-2">
          <div className="flex items-center gap-1.5 min-w-0">
            <span className="font-mono text-xs font-bold text-[var(--text-primary)]">
              {moveLabel} {activeMoment.played_san}
            </span>
            <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${labelMeta.badgeClass}`}>
              {labelMeta.symbol ? `${labelMeta.symbol} ${labelMeta.shortName}` : labelMeta.shortName}
            </span>
          </div>
          <div className="text-[11px] tabular-nums text-[var(--text-muted)]">
            {formatWinPct(activeMoment.win_pct_before)} →{" "}
            {formatWinPct(activeMoment.win_pct_after)}{" "}
            <span className="font-semibold text-rose-700 dark:text-rose-400">
              (-{activeMoment.win_pct_drop.toFixed(1)}%)
            </span>
          </div>
        </div>

        {/* Maia-3 Human Behavioral Calibration Pills */}
        {(trapTier !== null || showHumanBestMove) && (
          <div className="flex flex-col gap-1.5">
            {onDeviceMaiaSource && (
              <div className="text-[10px] font-medium text-slate-600 dark:text-slate-400">
                Computed on this device · {getMaia3TierLabel(onDeviceMaiaSource.tierId)} (
                {onDeviceMaiaSource.provider.toUpperCase()})
              </div>
            )}
            {trapTier !== null && trapPct !== null && (
              <div
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-semibold ${trapTier.className}`}
                title="Probability predicted by Maia-3 that a human opponent at this Elo finds Stockfish's refutation"
              >
                <Flame className="h-3.5 w-3.5 shrink-0" />
                <span>
                  {trapTier.label} — {trapPct}% of {trapEloLabel} players find this
                </span>
              </div>
            )}
            {showHumanBestMove && dossier?.human_best_move_san && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-sky-400 bg-sky-100 px-2.5 py-1.5 text-[11px] dark:border-sky-500/30 dark:bg-sky-500/10">
                <div className="flex items-center gap-1.5 font-semibold text-sky-900 dark:text-sky-300">
                  <UserCheck className="h-3.5 w-3.5 shrink-0 text-sky-800 dark:text-sky-400" />
                  <span>Human-Playable Best Move</span>
                  {isUnnaturalEngineBest && (
                    <span className="rounded bg-slate-200 px-1.5 py-0.5 text-[10px] font-medium text-slate-800 dark:bg-slate-500/25 dark:text-slate-300">
                      Preferred over engine #1
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-2 font-mono">
                  <strong className="text-emerald-800 dark:text-emerald-300">
                    {dossier.human_best_move_san}
                  </strong>
                  {dossier.human_best_move_prob !== null &&
                    dossier.human_best_move_prob !== undefined && (
                      <span className="font-sans text-[10px] text-slate-600 tabular-nums dark:text-slate-400">
                        {Math.round(dossier.human_best_move_prob * 100)}% played
                      </span>
                    )}
                  <span className="font-sans text-[10px] text-slate-600 tabular-nums dark:text-slate-400">
                    vs {activeMoment.best_san}
                    {dossier.best_move_human_prob !== null &&
                    dossier.best_move_human_prob !== undefined
                      ? ` (${Math.round(dossier.best_move_human_prob * 100)}%)`
                      : ""}
                  </span>
                </div>
              </div>
            )}
          </div>
        )}

        {/* Explain Button or Cached/Generated 4-Part Coaching Card */}
        {!explanation ? (
          <div className="space-y-2 rounded-xl border border-dashed border-[var(--border-subtle)] bg-[var(--bg-elevated)]/60 p-3 text-center">
            <p className="text-xs text-[var(--text-muted)]">
              Generate a Stockfish-verified 4-part coaching explanation for this
              turning point.
            </p>
            <button
              type="button"
              disabled={isExplaining}
              onClick={() => {
                onExplainMove(activeMoment.ply, false);
                engine?.run();
              }}
              className={`w-full ${ANALYZE_BUTTON_CLASS}`}
            >
              {isExplaining ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
              {isExplaining ? "Analyzing…" : "Analyze with AI"}
            </button>
            {explainError && (
              <p className="rounded-md border border-rose-400 bg-rose-100 px-2.5 py-1.5 text-[11px] text-rose-900 dark:border-rose-500/35 dark:bg-rose-500/10 dark:text-rose-300">
                {explainError}
              </p>
            )}
            {engine && <div className="text-left"><EngineEvidenceDetails engine={engine} /></div>}
          </div>
        ) : (
          <div className="space-y-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
            <VerificationBadge
              explanation={explanation}
              isLoading={isExplaining}
              onRetry={
                explanation.explanation_outcome === "template_fallback"
                  ? () => onExplainMove(activeMoment.ply, true)
                  : undefined
              }
            />
            {onDeviceMaiaSource && (
              <div className="flex justify-end">
                <button
                  type="button"
                  disabled={isExplaining}
                  onClick={() => onExplainMove(activeMoment.ply, true)}
                  className="inline-flex items-center gap-1 rounded border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-2 py-0.5 text-[10px] font-semibold text-sky-800 transition hover:bg-[var(--bg-hover)] disabled:opacity-50 dark:text-sky-300"
                  title="Regenerates this explanation (uses AI tokens) using your on-device Maia-3 probabilities"
                >
                  <RefreshCw className={`h-2.5 w-2.5 ${isExplaining ? "animate-spin" : ""}`} />
                  Re-explain with Maia-3
                </button>
              </div>
            )}

            {explainError && (
              <p className="rounded-md border border-rose-400 bg-rose-100 px-2 py-1 text-[11px] text-rose-900 dark:border-rose-500/35 dark:bg-rose-500/10 dark:text-rose-300">
                {explainError}
              </p>
            )}

            {/* 4-Part Contrastive Grounded Coaching Card */}
            <div className="space-y-2">
              <div className="rounded-lg border border-sky-300 bg-[var(--bg-panel)] p-2.5 dark:border-sky-500/25">
                <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-sky-800 dark:text-sky-400">
                  <Target className="h-3.5 w-3.5" />
                  1. Intent Read (What You Aimed For)
                </div>
                <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
                  {explanation.intent_read}
                </p>
              </div>

              <div className="rounded-lg border border-rose-300 bg-[var(--bg-panel)] p-2.5 dark:border-rose-500/25">
                <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-rose-700 dark:text-rose-400">
                  <Swords className="h-3.5 w-3.5" />
                  2. Concrete Punishment
                </div>
                <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
                  {explanation.concrete_punishment}
                </p>
              </div>

              <div className="rounded-lg border border-emerald-300 bg-[var(--bg-panel)] p-2.5 dark:border-emerald-500/25">
                <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-emerald-800 dark:text-emerald-400">
                  <Compass className="h-3.5 w-3.5" />
                  3. Better Plan
                </div>
                <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
                  {explanation.better_plan}
                </p>
              </div>

              <div className="rounded-lg border border-amber-300 bg-amber-50 p-2.5 dark:border-amber-500/30 dark:bg-amber-500/15">
                <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-amber-900 dark:text-amber-300">
                  <HelpCircle className="h-3.5 w-3.5" />
                  4. Checklist Question
                </div>
                <p className="text-xs font-medium leading-relaxed text-amber-900 dark:text-amber-200">
                  {explanation.checklist_question}
                </p>
              </div>
            </div>

            {/* Clickable Verified Variations */}
            <CitedVariationList
              variations={explanation.cited_variations}
              sourceKey={sourceKey}
              variationPlayback={variationPlayback}
              onSelectVariationMove={(variation, varIdx, stepIdx) =>
                onSelectVariationMove(activeMoment, variation, varIdx, stepIdx)
              }
            />
            {engine && !engine.pending && !engine.result && (
              <button type="button" onClick={engine.run} className={`w-full ${ANALYZE_BUTTON_CLASS}`}>
                <Sparkles className="h-3.5 w-3.5" />
                Analyze with AI
              </button>
            )}
            {engine && <EngineEvidenceDetails engine={engine} />}
          </div>
        )}
      </div>
    </div>
  );
}
