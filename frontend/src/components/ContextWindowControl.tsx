/** Chat memory size. The floor is locked so the coach's bio and the board summary always fit. */
import { useId, useState } from "react";
import { Info } from "lucide-react";
import {
  BALANCED_HEADROOM, CUSTOM_HEADROOM, DEEP_HEADROOM, MAX_REPLY_TOKENS, SUMMARY_RESERVE_TOKENS,
  TURNS_RESERVE_TOKENS, maxCostPerTurn,
} from "../sparring/coachSettings";
import type { PricingModelInfo } from "../types/api";

interface Props {
  coachName: string;
  floor: number;
  value: number | null;
  modelId: string;
  models: PricingModelInfo[];
  disabled: boolean;
  onChange: (tokens: number) => void;
}

export function ContextWindowControl({ coachName, floor, value, modelId, models, disabled, onChange }: Props) {
  const id = useId();
  const [showTip, setShowTip] = useState(false);
  const max = floor + CUSTOM_HEADROOM;
  const tokens = Math.min(max, Math.max(floor, value ?? floor + BALANCED_HEADROOM));
  const presets = [
    { label: "Minimum Safe", tokens: floor },
    { label: "Balanced", tokens: floor + BALANCED_HEADROOM },
    { label: "Deep Memory", tokens: floor + DEEP_HEADROOM },
  ];
  const custom = !presets.some(preset => preset.tokens === tokens);
  const pinned = floor - SUMMARY_RESERVE_TOKENS - TURNS_RESERVE_TOKENS - MAX_REPLY_TOKENS;
  // The three parts of the tooltip always add up to the selected window.
  const reserve = SUMMARY_RESERVE_TOKENS + MAX_REPLY_TOKENS;
  const chatWindow = tokens - pinned - reserve;
  const model = models.find(item => item.model_id === modelId);
  const cheap = models.filter(item => item.model_id === "gpt-6-luna" || item.model_id === "gemini-3.5-flash-lite");
  const count = (n: number) => n.toLocaleString("en-US");

  return (
    <fieldset disabled={disabled} className="min-w-0 space-y-2 text-sm">
      <legend className="sr-only">Context window</legend>
      <div className="relative flex flex-wrap items-center gap-2">
        <label htmlFor={id} className="font-semibold">Context Window</label>
        <span className="tabular-nums text-xs text-ink-secondary">{count(tokens)} tokens</span>
        <button type="button" aria-label="About the context window" aria-describedby={showTip ? `${id}-tip` : undefined}
          aria-expanded={showTip} onClick={() => setShowTip(true)} onFocus={() => setShowTip(true)}
          onBlur={() => setShowTip(false)} onMouseEnter={() => setShowTip(true)} onMouseLeave={() => setShowTip(false)}
          className="inline-flex size-7 items-center justify-center rounded-md border border-line-strong bg-elevated">
          <Info aria-hidden="true" className="h-3.5 w-3.5" />
        </button>
        {showTip && (
          <div id={`${id}-tip`} role="tooltip"
            className="absolute left-0 top-full z-20 w-full max-w-sm space-y-2 rounded-lg border border-line-strong bg-surface p-3 text-xs leading-relaxed text-ink shadow-2xl">
            <p>Pinned Bio + Rules: {count(pinned)} tok | Board &amp; Question Reserve: {count(reserve)} tok | Active Chat Window: {count(chatWindow)} tok</p>
            <p>Minimum is locked at {count(floor)} tokens for {coachName} so their full character bio, current board state, and your medium-sized questions are never forgotten.</p>
            {cheap.length > 0 && (
              <p>Tip: a lower-cost model such as {cheap.map(item => `${item.model_id} ($${item.input_per_1m.toFixed(2)}/1M input)`).join(" or ")} costs a fraction as much, so a larger window stays inexpensive.</p>
            )}
          </div>
        )}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {presets.map(preset => (
          <button key={preset.label} type="button" aria-pressed={preset.tokens === tokens}
            onClick={() => onChange(preset.tokens)}
            className="min-h-8 rounded-lg border border-line-strong bg-elevated px-2 text-xs font-semibold aria-pressed:border-emerald-700 aria-pressed:bg-emerald-100 aria-pressed:text-emerald-900 disabled:opacity-50 dark:aria-pressed:border-emerald-400 dark:aria-pressed:bg-emerald-500/15 dark:aria-pressed:text-emerald-200">
            {preset.label}
          </button>
        ))}
        <span className={`inline-flex min-h-8 items-center rounded-lg border px-2 text-xs font-semibold ${custom
          ? "border-emerald-700 bg-emerald-100 text-emerald-900 dark:border-emerald-400 dark:bg-emerald-500/15 dark:text-emerald-200"
          : "border-line text-ink-secondary"}`}>Custom Slider</span>
      </div>
      <div className="relative">
        <input id={id} type="range" min={0} max={max} step={1} value={tokens}
          aria-valuemin={floor} aria-valuetext={`${count(tokens)} tokens`}
          onChange={event => onChange(Math.max(floor, Number(event.target.value)))}
          className="block w-full accent-action" />
        <span aria-hidden="true" style={{ width: `${(floor / max) * 100}%` }}
          className="pointer-events-none absolute left-0 top-1/2 h-2 -translate-y-1/2 rounded-l bg-slate-500/50" />
      </div>
      <p className="text-xs text-ink-secondary">
        Shaded part is locked.
        {model && ` At most $${maxCostPerTurn(model, tokens).toFixed(5)} per reply with ${model.model_id}.`}
      </p>
    </fieldset>
  );
}
