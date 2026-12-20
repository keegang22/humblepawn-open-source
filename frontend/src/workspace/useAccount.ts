/** Account settings, pricing catalog, guest sessionStorage BYOK wallet, encrypted server wallet keys, and spend tracking. */
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  deleteWalletKey,
  fetchPricingCatalog,
  fetchSettings,
  fetchWalletKeys,
  updateSettings,
  upsertWalletKey,
} from "../api/client";
import type { ThemePreference } from "../components/SettingsModal";
import type {
  AuthUser,
  PricingCatalogResponse,
  SettingsUpdateRequest,
  UsageCostBreakdown,
  UserSettingsResponse,
  WalletKeysResponse,
} from "../types/api";
import {
  type ByokProvider,
  type ByokWalletState,
  getActiveByokHeaders,
  loadWalletState,
  saveWalletState,
} from "../utils/byokWallet";
import type { WorkspaceControls } from "./useWorkspace";

export function useAccount(authUser: AuthUser | null, controls: WorkspaceControls) {
  const { setStatusToast, applyTheme } = controls;
  const [serverWalletKeys, setServerWalletKeys] =
    useState<WalletKeysResponse | null>(null);
  // BYOK Wallet (guest sessionStorage + active provider/model preferences)
  const [wallet, setWallet] = useState<ByokWalletState>(() => loadWalletState());
  const [pricingCatalog, setPricingCatalog] =
    useState<PricingCatalogResponse | null>(null);

  const [settings, setSettings] = useState<UserSettingsResponse | null>(null);
  const [accountError, setAccountError] = useState<string | null>(null);

  const updateWallet = useCallback(
    (updater: (prev: ByokWalletState) => ByokWalletState) => setWallet(updater), [],
  );

  useEffect(() => {
    if (!saveWalletState(wallet)) {
      setAccountError("Browser session storage is unavailable. Guest keys will only work on this page.");
    }
  }, [wallet]);

  const recordUsageSpend = useCallback((usage?: UsageCostBreakdown | null) => {
    if (!usage?.provider || !usage.exact_cost_usd) return;
    const provider = usage.provider;
    const delta = usage.exact_cost_usd;
    if (authUser) {
      setServerWalletKeys((previous) => {
        if (!previous?.keys[provider].connected) return previous;
        const meta = previous.keys[provider];
        // Round to nanodollars to prevent float drift across repeated micro-cost additions.
        const updated = { ...meta, spent_usd: Number((meta.spent_usd + delta).toFixed(9)) };
        return { ...previous, keys: { ...previous.keys, [provider]: updated } };
      });
      return;
    }
    updateWallet((prev) => {
      if (!(provider === "openai" ? prev.openaiKey : prev.geminiKey)) return prev;
      const key = provider === "openai" ? "openaiSpentUsd" : "geminiSpentUsd";
      return { ...prev, [key]: Number((prev[key] + delta).toFixed(9)) };
    });
  }, [authUser, updateWallet]);

  const refreshSettings = useCallback(async (signal?: AbortSignal) => {
    try {
      const next = await fetchSettings(signal);
      if (!signal?.aborted) setSettings(next);
      if (authUser) {
        const keys = await fetchWalletKeys(signal);
        if (!signal?.aborted) setServerWalletKeys(keys);
      }
      if (!signal?.aborted) setAccountError(null);
    } catch (error) {
      if (!signal?.aborted) setAccountError(error instanceof Error ? error.message : "Could not load your settings.");
    }
  }, [authUser]);

  useEffect(() => {
    const controller = new AbortController();
    void refreshSettings(controller.signal);
    void fetchPricingCatalog(controller.signal).then(setPricingCatalog).catch(() => {
      if (!controller.signal.aborted) setStatusToast("Provider pricing is unavailable.");
    });
    return () => controller.abort();
  }, [refreshSettings, setStatusToast]);

  const handleSaveServerKey = useCallback(
    async (
      provider: ByokProvider,
      apiKey: string | null,
      budgetCapUsd: number | null | undefined,
    ) => {
      const payload: { api_key?: string | null; budget_cap_usd?: number | null } =
        {};
      if (apiKey !== null) payload.api_key = apiKey;
      if (budgetCapUsd !== undefined) payload.budget_cap_usd = budgetCapUsd;
      const updated = await upsertWalletKey(provider, payload);
      setServerWalletKeys(updated);
      setStatusToast(
        `${provider === "gemini" ? "Gemini" : "OpenAI API"} encrypted wallet saved.`,
      );
    },
    [setStatusToast],
  );

  const handleDeleteServerKey = useCallback(async (provider: ByokProvider) => {
    const updated = await deleteWalletKey(provider);
    setServerWalletKeys(updated);
    setStatusToast(
      `${provider === "gemini" ? "Gemini" : "OpenAI API"} key deleted from your account.`,
    );
  }, [setStatusToast]);

  const handleSaveSettings = useCallback(
    async (payload: SettingsUpdateRequest, nextTheme: ThemePreference) => {
      setSettings(await updateSettings(payload));
      applyTheme(nextTheme);
    }, [applyTheme],
  );

  const byokHeaders = useMemo(
    () => getActiveByokHeaders(wallet, authUser !== null),
    [authUser, wallet],
  );

  return {
    authUser, wallet, serverWalletKeys, updateWallet, handleSaveServerKey, handleDeleteServerKey,
    recordUsageSpend, pricingCatalog, byokHeaders, settings, refreshSettings, handleSaveSettings, accountError,
  };
}

export type Account = ReturnType<typeof useAccount>;
