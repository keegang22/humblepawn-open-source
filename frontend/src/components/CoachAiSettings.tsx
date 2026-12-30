/** AI options for a coach match: personality, proactive comments, provider, budget and memory. */
import { useId, useState } from "react";
import { ContextWindowControl } from "./ContextWindowControl";
import {
  MAX_TOKEN_CAP, MIN_TOKEN_CAP, chatModelId, clampTokenCap, type CoachSettings,
} from "../sparring/coachSettings";
import type { CoachRegistryEntry, PricingModelInfo } from "../types/api";
import type { ByokWalletState } from "../utils/byokWallet";
import { openWallet } from "../utils/walletEvents";

interface Props {
  coach: CoachRegistryEntry;
  settings: CoachSettings;
  onChange: (next: CoachSettings) => void;
  wallet: ByokWalletState;
  connected: boolean;
  models: PricingModelInfo[];
  disabled: boolean;
}

export function CoachAiSettings({ coach, settings, onChange, wallet, connected, models, disabled }: Props) {
  const capId = useId();
  const [capDraft, setCapDraft] = useState<string | null>(null);
  const provider = wallet.activeProvider === "openai" ? "OpenAI API" : "Gemini API";

  function commitCap() {
    if (capDraft === null) return;
    onChange({ ...settings, tokenCap: clampTokenCap(Number(capDraft)) });
    setCapDraft(null);
  }

  return (
    <div className="space-y-3 text-sm">
      <label className="flex items-start gap-2">
        <input name="zeroPersonality" type="checkbox" className="mt-0.5 size-4 shrink-0 accent-action"
          checked={settings.zeroPersonality} disabled={disabled}
          onChange={event => onChange({ ...settings, zeroPersonality: event.target.checked })} />
        <span className="font-semibold">Play Without Personality (0 AI Tokens)</span>
      </label>
      {!settings.zeroPersonality && (
        <>
          <label className="flex items-start gap-2">
            <input name="speakToMe" type="checkbox" className="mt-0.5 size-4 shrink-0 accent-action"
              checked={settings.speakToMe} disabled={disabled}
              onChange={event => onChange({ ...settings, speakToMe: event.target.checked })} />
            <span>
              <span className="font-semibold">Speak to Me</span>
              <span className="block text-xs text-ink-secondary">
                {coach.name} comments on turning points without being asked. Each comment uses tokens from your key.
              </span>
            </span>
          </label>
          <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            <span className="font-semibold">Your key:</span>
            <span>{provider} · {chatModelId(wallet)} · {connected ? "connected" : "not connected"}</span>
            <button type="button" className="font-semibold underline" onClick={openWallet}>Open Wallet</button>
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor={capId} className="font-semibold">Token cap per game</label>
            <input id={capId} type="number" inputMode="numeric" min={MIN_TOKEN_CAP} max={MAX_TOKEN_CAP} step={500}
              value={capDraft ?? String(settings.tokenCap)} disabled={disabled}
              onChange={event => setCapDraft(event.target.value)} onBlur={commitCap}
              onKeyDown={event => { if (event.key === "Enter") commitCap(); }}
              className="min-h-9 w-28 rounded-lg border border-line-strong bg-surface px-2 tabular-nums" />
          </div>
          {coach.min_context_tokens !== null && (
            <ContextWindowControl coachName={coach.name} floor={coach.min_context_tokens}
              value={settings.contextWindow} modelId={chatModelId(wallet)} models={models} disabled={disabled}
              onChange={tokens => onChange({ ...settings, contextWindow: tokens })} />
          )}
        </>
      )}
    </div>
  );
}
