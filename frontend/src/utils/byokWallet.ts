/** Guest BYOK wallet state persisted in tab-scoped sessionStorage plus request header and spend-summary helpers. */
export type ByokProvider = "gemini" | "openai";

export type GeminiModelChoice =
  | "smart_hybrid"
  | "gemini-3.5-flash-lite"
  | "gemini-4-hydrogen"
  | "gemini-4-neon";

export type OpenAIModelChoice =
  | "smart_hybrid"
  | "gpt-6-luna"
  | "gpt-6.1-terra"
  | "gpt-6.2-sol";

export interface ByokWalletState {
  activeProvider: ByokProvider;
  geminiModel: GeminiModelChoice;
  openaiModel: OpenAIModelChoice;
  geminiKey: string;
  openaiKey: string;
  geminiBudgetCapUsd: string;
  openaiBudgetCapUsd: string;
  geminiSpentUsd: number;
  openaiSpentUsd: number;
}

const WALLET_STORAGE_KEY = "chess4_byok_wallet_v1";

export const GEMINI_MODELS: { id: GeminiModelChoice; label: string; hint: string }[] = [
  { id: "smart_hybrid", label: "Smart Hybrid", hint: "Flash-Lite blunders · Neon nuance" },
  { id: "gemini-3.5-flash-lite", label: "gemini-3.5-flash-lite", hint: "$0.30 / $2.50 per 1M" },
  { id: "gemini-4-hydrogen", label: "gemini-4-hydrogen", hint: "$1.50 / $7.50 per 1M" },
  { id: "gemini-4-neon", label: "gemini-4-neon", hint: "$3.00 / $15.00 per 1M" },
];

export const OPENAI_MODELS: { id: OpenAIModelChoice; label: string; hint: string }[] = [
  { id: "smart_hybrid", label: "Smart Hybrid", hint: "Luna blunders · Sol nuance" },
  { id: "gpt-6-luna", label: "gpt-6-luna", hint: "$0.10 / $0.50 per 1M" },
  { id: "gpt-6.1-terra", label: "gpt-6.1-terra", hint: "$1.00 / $5.00 per 1M" },
  { id: "gpt-6.2-sol", label: "gpt-6.2-sol", hint: "$2.00 / $10.00 per 1M" },
];

export const DEFAULT_WALLET_STATE: ByokWalletState = {
  activeProvider: "gemini",
  geminiModel: "smart_hybrid",
  openaiModel: "smart_hybrid",
  geminiKey: "",
  openaiKey: "",
  geminiBudgetCapUsd: "",
  openaiBudgetCapUsd: "",
  geminiSpentUsd: 0,
  openaiSpentUsd: 0,
};

export function loadWalletState(): ByokWalletState {
  if (typeof window === "undefined") return { ...DEFAULT_WALLET_STATE };
  try {
    const raw = window.sessionStorage.getItem(WALLET_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_WALLET_STATE };
    const parsed = JSON.parse(raw) as Partial<ByokWalletState>;
    return {
      activeProvider: parsed.activeProvider === "openai" ? "openai" : "gemini",
      geminiModel: parsed.geminiModel ?? "smart_hybrid",
      openaiModel: parsed.openaiModel ?? "smart_hybrid",
      geminiKey: typeof parsed.geminiKey === "string" ? parsed.geminiKey : "",
      openaiKey: typeof parsed.openaiKey === "string" ? parsed.openaiKey : "",
      geminiBudgetCapUsd:
        typeof parsed.geminiBudgetCapUsd === "string" ? parsed.geminiBudgetCapUsd : "",
      openaiBudgetCapUsd:
        typeof parsed.openaiBudgetCapUsd === "string" ? parsed.openaiBudgetCapUsd : "",
      geminiSpentUsd:
        typeof parsed.geminiSpentUsd === "number" && Number.isFinite(parsed.geminiSpentUsd)
          ? Math.max(0, parsed.geminiSpentUsd)
          : 0,
      openaiSpentUsd:
        typeof parsed.openaiSpentUsd === "number" && Number.isFinite(parsed.openaiSpentUsd)
          ? Math.max(0, parsed.openaiSpentUsd)
          : 0,
    };
  } catch {
    return { ...DEFAULT_WALLET_STATE };
  }
}

export function saveWalletState(state: ByokWalletState): boolean {
  if (typeof window === "undefined") return false;
  try {
    window.sessionStorage.setItem(WALLET_STORAGE_KEY, JSON.stringify(state));
    return true;
  } catch {
    return false;
  }
}

import type { WalletKeysResponse } from "../types/api";

export function getActiveByokHeaders(
  state: ByokWalletState,
  isAuthenticated = false,
): Record<string, string> {
  const provider = state.activeProvider;
  const key = (provider === "openai" ? state.openaiKey : state.geminiKey).trim();
  const model = provider === "openai" ? state.openaiModel : state.geminiModel;
  const headers: Record<string, string> = {
    "X-BYOK-Provider": provider,
    "X-BYOK-Model": model,
  };
  // Signed-in calls use server-side MultiFernet keys; never send guest keys alongside a session cookie.
  if (!isAuthenticated && key) {
    headers["X-BYOK-API-Key"] = key;
  }
  return headers;
}

export function isWalletConnected(
  state: ByokWalletState,
  serverWalletKeys: WalletKeysResponse | null = null,
): boolean {
  if (serverWalletKeys) {
    return (
      serverWalletKeys.keys.gemini.connected ||
      serverWalletKeys.keys.openai.connected
    );
  }
  return (
    state.geminiKey.trim().length > 0 || state.openaiKey.trim().length > 0
  );
}

export function getActiveProviderSpend(
  state: ByokWalletState,
  serverWalletKeys: WalletKeysResponse | null = null,
): {
  spentUsd: number;
  capUsd: number | null;
  connected: boolean;
  keyLast4: string | null;
  storageMode: "encrypted_db" | "guest_session";
} {
  const isOpenAi = state.activeProvider === "openai";
  const spentUsd = isOpenAi ? state.openaiSpentUsd : state.geminiSpentUsd;

  if (serverWalletKeys) {
    const meta = isOpenAi
      ? serverWalletKeys.keys.openai
      : serverWalletKeys.keys.gemini;
    return {
      spentUsd: meta.spent_usd,
      capUsd: meta.budget_cap_usd ?? null,
      connected: meta.connected,
      keyLast4: meta.key_last4,
      storageMode: "encrypted_db",
    };
  }

  const key = (isOpenAi ? state.openaiKey : state.geminiKey).trim();
  const rawCap = (
    isOpenAi ? state.openaiBudgetCapUsd : state.geminiBudgetCapUsd
  ).trim();
  const parsedCap = rawCap ? Number.parseFloat(rawCap) : Number.NaN;
  const capUsd =
    Number.isFinite(parsedCap) && parsedCap > 0 ? parsedCap : null;
  return {
    spentUsd,
    capUsd,
    connected: key.length > 0,
    keyLast4: key.length > 4 ? key.slice(-4) : null,
    storageMode: "guest_session",
  };
}
