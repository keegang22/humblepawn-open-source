/** Coach options shared by the lobby, the live match and the chat drawer. Mirrors backend budgets. */
import type { PricingModelInfo } from "../types/api";
import type { ByokWalletState } from "../utils/byokWallet";

export const MAX_REPLY_TOKENS = 160;
export const SUMMARY_RESERVE_TOKENS = 300;
export const TURNS_RESERVE_TOKENS = 900;
export const DEFAULT_TOKEN_CAP = 3000;
export const MIN_TOKEN_CAP = 500;
export const MAX_TOKEN_CAP = 100000;
export const BALANCED_HEADROOM = 1200;
export const DEEP_HEADROOM = 4000;
export const CUSTOM_HEADROOM = 8000;
const REASONING_HEADROOM = 1024;
const REASONING_MODELS = new Set(["gemini-4-neon", "gemini-4-hydrogen", "gpt-6.2-sol", "gpt-6.1-terra"]);

export interface CoachSettings {
  zeroPersonality: boolean;
  speakToMe: boolean;
  tokenCap: number;
  contextWindow: number | null;
}

export function clampTokenCap(value: number): number {
  if (!Number.isFinite(value)) return DEFAULT_TOKEN_CAP;
  return Math.min(MAX_TOKEN_CAP, Math.max(MIN_TOKEN_CAP, Math.round(value)));
}

/** Smart Hybrid chats on the low-cost model, matching the server's choice. */
export function chatModelId(wallet: ByokWalletState): string {
  const openai = wallet.activeProvider === "openai";
  const chosen = openai ? wallet.openaiModel : wallet.geminiModel;
  if (chosen !== "smart_hybrid") return chosen;
  return openai ? "gpt-6-luna" : "gemini-3.5-flash-lite";
}

/** Upper bound for one reply: a full context window plus the largest permitted output. */
export function maxCostPerTurn(model: PricingModelInfo, contextWindow: number): number {
  const output = MAX_REPLY_TOKENS + (REASONING_MODELS.has(model.model_id) ? REASONING_HEADROOM : 0);
  const input = contextWindow - MAX_REPLY_TOKENS;
  return (input * model.input_per_1m + output * model.output_per_1m) / 1_000_000;
}
