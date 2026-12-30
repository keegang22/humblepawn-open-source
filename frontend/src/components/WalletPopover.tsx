/** BYOK provider/model picker and key management popover (guest tab sessionStorage vs signed-in MultiFernet server storage). */
import { ModalFrame } from "./ModalFrame";
import { useEffect, useId, useState } from "react";
import {
  AlertTriangle,
  Check,
  ExternalLink,
  KeyRound,
  Loader2,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
import { APP_NAME, PROVIDER_LINKS } from "../config/brand";
import type {
  AuthUser,
  PricingCatalogResponse,
  UsageCostBreakdown,
  WalletKeysResponse,
} from "../types/api";
import {
  GEMINI_MODELS,
  OPENAI_MODELS,
  type ByokProvider,
  type ByokWalletState,
  type GeminiModelChoice,
  type OpenAIModelChoice,
  getActiveProviderSpend,
} from "../utils/byokWallet";
import { formatUsd } from "../utils/chessHelpers";
import { GeminiKeyTest } from "./GeminiKeyTest";

interface WalletPopoverProps {
  open: boolean;
  onClose: () => void;
  authUser: AuthUser | null;
  wallet: ByokWalletState;
  serverWalletKeys: WalletKeysResponse | null;
  onUpdateWallet: (updater: (prev: ByokWalletState) => ByokWalletState) => void;
  onSaveServerKey: (
    provider: ByokProvider,
    apiKey: string | null,
    budgetCapUsd: number | null | undefined,
  ) => Promise<void>;
  onDeleteServerKey: (provider: ByokProvider) => Promise<void>;
  pricingCatalog: PricingCatalogResponse | null;
  onSpendUsage: (usage?: UsageCostBreakdown | null) => void;
}

function SecurityTooltipBadge() {
  const tooltipId = useId();
  const [tooltipOpen, setTooltipOpen] = useState(false);

  return (
    <div
      className="inline-flex"
      onMouseEnter={() => setTooltipOpen(true)}
      onMouseLeave={() => setTooltipOpen(false)}
    >
      <button
        type="button"
        onClick={() => setTooltipOpen(true)}
        onFocus={() => setTooltipOpen(true)}
        onBlur={() => setTooltipOpen(false)}
        className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-slate-400 bg-slate-100 text-slate-700 transition hover:bg-slate-200 focus-visible:ring-2 focus-visible:ring-sky-700 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-300 dark:hover:bg-slate-700 dark:focus-visible:ring-sky-400"
        aria-label="How your API key is secured"
        aria-expanded={tooltipOpen}
        aria-describedby={tooltipOpen ? tooltipId : undefined}
      >
        <ShieldCheck className="h-3.5 w-3.5 text-emerald-700 dark:text-emerald-400" />
      </button>

      {tooltipOpen && (
        <div
          id={tooltipId}
          role="tooltip"
          className="absolute right-0 top-full z-10 w-72 max-w-full rounded-lg border border-[var(--border-strong)] bg-[var(--bg-panel)] p-3 text-[11px] leading-relaxed text-slate-900 shadow-2xl dark:text-slate-100"
        >
          <p className="font-semibold text-emerald-800 dark:text-emerald-300">
            How Your Key Is Handled
          </p>
          <ul className="mt-1.5 list-disc space-y-1 pl-4 text-slate-700 dark:text-slate-300">
            <li>
              <strong>Guest mode:</strong> Keys stay strictly in this browser
              tab&apos;s <code className="font-mono">sessionStorage</code>,
              clear when you close the tab, and travel per request in HTTPS
              headers—never saved to SQLite or logged.
            </li>
            <li>
              <strong>Signed-in mode:</strong> Server-side MultiFernet
              authenticated encryption (AES-128-CBC + HMAC-SHA256) decrypted
              only in memory when calling your chosen AI provider, never
              returned or logged.
            </li>
            <li>
              We recommend setting API key restrictions and provider spend
              limits before connecting.
            </li>
          </ul>
        </div>
      )}
    </div>
  );
}

export function WalletPopover({
  open,
  onClose,
  authUser,
  wallet,
  serverWalletKeys,
  onUpdateWallet,
  onSaveServerKey,
  onDeleteServerKey,
  pricingCatalog,
  onSpendUsage,
}: WalletPopoverProps) {
  const isSignedIn = authUser !== null;

  const [geminiDraft, setGeminiDraft] = useState(
    isSignedIn ? "" : wallet.geminiKey,
  );
  const [openaiDraft, setOpenaiDraft] = useState(
    isSignedIn ? "" : wallet.openaiKey,
  );
  const [geminiCapDraft, setGeminiCapDraft] = useState(
    isSignedIn
      ? serverWalletKeys?.keys.gemini.budget_cap_usd != null
        ? String(serverWalletKeys.keys.gemini.budget_cap_usd)
        : ""
      : wallet.geminiBudgetCapUsd,
  );
  const [openaiCapDraft, setOpenaiCapDraft] = useState(
    isSignedIn
      ? serverWalletKeys?.keys.openai.budget_cap_usd != null
        ? String(serverWalletKeys.keys.openai.budget_cap_usd)
        : ""
      : wallet.openaiBudgetCapUsd,
  );
  const [busyProvider, setBusyProvider] = useState<ByokProvider | null>(null);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [errorNotice, setErrorNotice] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setErrorNotice(null);
    if (isSignedIn) {
      // Never hydrate encrypted server keys back into client input fields.
      setGeminiDraft("");
      setOpenaiDraft("");
      setGeminiCapDraft(
        serverWalletKeys?.keys.gemini.budget_cap_usd != null
          ? String(serverWalletKeys.keys.gemini.budget_cap_usd)
          : "",
      );
      setOpenaiCapDraft(
        serverWalletKeys?.keys.openai.budget_cap_usd != null
          ? String(serverWalletKeys.keys.openai.budget_cap_usd)
          : "",
      );
    } else {
      setGeminiDraft(wallet.geminiKey);
      setOpenaiDraft(wallet.openaiKey);
      setGeminiCapDraft(wallet.geminiBudgetCapUsd);
      setOpenaiCapDraft(wallet.openaiBudgetCapUsd);
    }
  }, [
    open,
    isSignedIn,
    serverWalletKeys,
    wallet.geminiKey,
    wallet.openaiKey,
    wallet.geminiBudgetCapUsd,
    wallet.openaiBudgetCapUsd,
  ]);

  if (!open) return null;

  const activeSpend = getActiveProviderSpend(
    wallet,
    isSignedIn ? serverWalletKeys : null,
  );
  const ratesDate = pricingCatalog?.rates_verified_date ?? "2026-12-18";

  const geminiMeta = isSignedIn ? serverWalletKeys?.keys.gemini ?? null : null;
  const openaiMeta = isSignedIn ? serverWalletKeys?.keys.openai ?? null : null;
  const geminiConnected = isSignedIn
    ? Boolean(geminiMeta?.connected)
    : wallet.geminiKey.trim().length > 0;
  const openaiConnected = isSignedIn
    ? Boolean(openaiMeta?.connected)
    : wallet.openaiKey.trim().length > 0;

  const parseCap = (raw: string): number | null => {
    const cleaned = raw.trim();
    if (!cleaned) return null;
    const parsed = Number.parseFloat(cleaned);
    return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
  };

  const handleSaveKey = async (provider: ByokProvider) => {
    const cleaned = (provider === "gemini" ? geminiDraft : openaiDraft).trim();
    const capRaw = provider === "gemini" ? geminiCapDraft : openaiCapDraft;
    setErrorNotice(null);

    if (isSignedIn) {
      const alreadyConnected =
        provider === "gemini" ? geminiConnected : openaiConnected;
      if (!cleaned && !alreadyConnected) return;
      setBusyProvider(provider);
      try {
        await onSaveServerKey(provider, cleaned || null, parseCap(capRaw));
        onUpdateWallet((prev) => ({
          ...prev,
          activeProvider: provider,
        }));
        if (provider === "gemini") setGeminiDraft("");
        else setOpenaiDraft("");
        setSavedNotice(
          provider === "gemini"
            ? cleaned
              ? "Google Gemini API key encrypted & saved to your account."
              : "Google Gemini budget cap updated."
            : cleaned
              ? "OpenAI API key encrypted & saved to your account."
              : "OpenAI API budget cap updated.",
        );
        window.setTimeout(() => setSavedNotice(null), 3000);
      } catch (err) {
        setErrorNotice(
          err instanceof Error ? err.message : "Failed to save encrypted key.",
        );
      } finally {
        setBusyProvider(null);
      }
      return;
    }

    if (!cleaned) return;
    onUpdateWallet((prev) => ({
      ...prev,
      activeProvider: provider,
      ...(provider === "gemini"
        ? { geminiKey: cleaned, geminiBudgetCapUsd: capRaw }
        : { openaiKey: cleaned, openaiBudgetCapUsd: capRaw }),
    }));
    setSavedNotice(
      provider === "gemini"
        ? "Google Gemini API key connected in tab session."
        : "OpenAI API key connected in tab session.",
    );
    window.setTimeout(() => setSavedNotice(null), 3000);
  };

  const handleClearKey = async (provider: ByokProvider) => {
    setErrorNotice(null);
    if (isSignedIn) {
      setBusyProvider(provider);
      try {
        await onDeleteServerKey(provider);
        if (provider === "gemini") {
          setGeminiDraft("");
          setGeminiCapDraft("");
        } else {
          setOpenaiDraft("");
          setOpenaiCapDraft("");
        }
        setSavedNotice(
          provider === "gemini"
            ? "Google Gemini API key removed from your account."
            : "OpenAI API key removed from your account.",
        );
        window.setTimeout(() => setSavedNotice(null), 3000);
      } catch (err) {
        setErrorNotice(
          err instanceof Error ? err.message : "Failed to remove saved key.",
        );
      } finally {
        setBusyProvider(null);
      }
      return;
    }

    if (provider === "gemini") {
      setGeminiDraft("");
    } else {
      setOpenaiDraft("");
    }
    onUpdateWallet((prev) => ({
      ...prev,
      ...(provider === "gemini" ? { geminiKey: "" } : { openaiKey: "" }),
    }));
  };

  return (
    <ModalFrame titleId="wallet-modal-title" onClose={onClose} className="max-w-2xl text-xs open:flex open:flex-col">
      {/* Header */}
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-line px-4 py-3 sm:px-5">
        <div className="flex items-center gap-2">
          <KeyRound className="h-4 w-4 text-emerald-700 dark:text-emerald-400" />
          <div>
            <div className="flex flex-wrap items-center gap-1.5">
              <h2 id="wallet-modal-title" className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                AI Key Wallet (BYOK)
              </h2>
              <span
                data-testid="wallet-storage-badge"
                className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                  isSignedIn
                    ? "bg-emerald-100 text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300"
                    : "bg-slate-200 text-slate-800 dark:bg-slate-700 dark:text-slate-200"
                }`}
              >
                {isSignedIn ? "Encrypted Account" : "Guest Tab"}
              </span>
            </div>
            <p className="text-[11px] text-slate-600 dark:text-slate-400">
              {isSignedIn
                ? `Encrypted with MultiFernet for @${authUser.username} · Rates verified ${ratesDate}`
                : `Guest keys stay in browser-tab sessionStorage only · Rates verified ${ratesDate}`}
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-slate-600 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
          aria-label="Close wallet popover"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="min-h-0 space-y-3.5 overflow-y-auto overscroll-contain p-4 sm:p-5">
        {/* Active Provider & Model Selector */}
        <div className="space-y-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-600 dark:text-slate-400">
              Active AI Provider &amp; Model
            </span>
            <span className="tabular-nums text-[11px] font-semibold text-slate-700 dark:text-slate-300">
              Session:{" "}
              {activeSpend.capUsd !== null
                ? `${formatUsd(activeSpend.spentUsd)} / ${formatUsd(activeSpend.capUsd)}`
                : `${formatUsd(activeSpend.spentUsd)} spent`}
            </span>
          </div>

          <div className="grid grid-cols-2 gap-1.5">
            <button
              type="button"
              onClick={() =>
                onUpdateWallet((prev) => ({ ...prev, activeProvider: "gemini" }))
              }
              aria-pressed={wallet.activeProvider === "gemini"}
              className={`rounded-lg border px-2.5 py-2 text-left transition ${
                wallet.activeProvider === "gemini"
                  ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/50 dark:bg-sky-500/20 dark:text-sky-200"
                  : "border-[var(--border-subtle)] bg-[var(--bg-panel)] text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
              }`}
            >
              <div className="font-semibold">
                Google Gemini API
                {wallet.activeProvider === "gemini" && <span className="ml-1 text-[10px]">Active</span>}
              </div>
              <div className="text-[10px] opacity-80">
                {geminiConnected
                  ? geminiMeta?.key_last4
                    ? `Encrypted (••••${geminiMeta.key_last4})`
                    : "Key connected"
                  : "Not connected"}
              </div>
            </button>

            <button
              type="button"
              onClick={() =>
                onUpdateWallet((prev) => ({ ...prev, activeProvider: "openai" }))
              }
              aria-pressed={wallet.activeProvider === "openai"}
              className={`rounded-lg border px-2.5 py-2 text-left transition ${
                wallet.activeProvider === "openai"
                  ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/50 dark:bg-sky-500/20 dark:text-sky-200"
                  : "border-[var(--border-subtle)] bg-[var(--bg-panel)] text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
              }`}
            >
              <div className="font-semibold">
                OpenAI API
                {wallet.activeProvider === "openai" && <span className="ml-1 text-[10px]">Active</span>}
              </div>
              <div className="text-[10px] opacity-80">
                {openaiConnected && openaiMeta?.key_last4
                  ? `Encrypted (••••${openaiMeta.key_last4})`
                  : "separate from ChatGPT plan"}
              </div>
            </button>
          </div>

          {/* Model picker for active provider */}
          <div>
            <label
              htmlFor="wallet-model-select"
              className="mb-1 block text-[11px] font-medium text-slate-700 dark:text-slate-300"
            >
              Model ({wallet.activeProvider === "gemini" ? "Gemini" : "OpenAI API"})
            </label>
            <select
              id="wallet-model-select"
              value={
                wallet.activeProvider === "gemini"
                  ? wallet.geminiModel
                  : wallet.openaiModel
              }
              onChange={(e) => {
                const val = e.target.value;
                onUpdateWallet((prev) =>
                  prev.activeProvider === "gemini"
                    ? { ...prev, geminiModel: val as GeminiModelChoice }
                    : { ...prev, openaiModel: val as OpenAIModelChoice },
                );
              }}
              className="w-full rounded-lg border border-slate-500 bg-[var(--bg-panel)] px-2.5 py-1.5 text-xs text-slate-900 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:focus-visible:ring-sky-400"
            >
              {(wallet.activeProvider === "gemini"
                ? GEMINI_MODELS
                : OPENAI_MODELS
              ).map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label} ({m.hint})
                </option>
              ))}
            </select>
          </div>
        </div>

        {/* Positive Green Key Entry Rows */}
        <div className="space-y-2.5">
          {/* Row 1: Google Gemini API Key */}
          <div className="rounded-lg border border-line bg-elevated p-3">
            <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <a
                  href={PROVIDER_LINKS.geminiKeys}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-0.5 font-semibold text-emerald-800 underline hover:text-emerald-900 dark:text-emerald-400 dark:hover:text-emerald-300"
                >
                  Get
                  <ExternalLink className="h-3 w-3" />
                </a>
                <span className="font-semibold text-slate-900 dark:text-slate-100">
                  Google Gemini API Key:
                </span>
              </div>
              <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
                Free tier available
              </span>
            </div>

            {isSignedIn && geminiConnected && geminiMeta?.key_last4 && (
              <div className="mb-1.5 text-[11px] font-medium text-emerald-900 dark:text-emerald-300">
                Saved encrypted key ending in{" "}
                <code className="font-mono font-semibold">
                  ••••{geminiMeta.key_last4}
                </code>
              </div>
            )}

            <div className="relative flex flex-wrap items-center gap-1.5">
              <input
                type="password"
                name="geminiApiKey"
                aria-label="Google Gemini API Key"
                value={geminiDraft}
                onChange={(e) => setGeminiDraft(e.target.value)}
                placeholder={
                  isSignedIn && geminiConnected && geminiMeta?.key_last4
                    ? `Enter new key to replace ••••${geminiMeta.key_last4}`
                    : "Paste AIza... or AQ... key"
                }
                autoComplete="off"
                className="min-w-0 flex-1 rounded-md border border-slate-500 bg-[var(--bg-panel)] px-2.5 py-1.5 font-mono text-[11px] text-slate-900 placeholder:text-slate-500 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:placeholder:text-slate-400 dark:focus-visible:ring-sky-400"
              />
              <button
                type="button"
                onClick={() => void handleSaveKey("gemini")}
                disabled={
                  busyProvider === "gemini" ||
                  (!geminiDraft.trim() && !(isSignedIn && geminiConnected))
                }
                className="inline-flex h-7 shrink-0 items-center gap-1 rounded-md bg-[#047857] px-2.5 text-[11px] font-semibold text-white transition hover:bg-[#065F46] disabled:opacity-45 dark:bg-[#34D399] dark:text-[#022C22] dark:hover:bg-[#6EE7B7]"
              >
                {busyProvider === "gemini" ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Check className="h-3 w-3" />
                )}
                {geminiConnected ? "Update" : "Connect"}
              </button>
              <SecurityTooltipBadge />
              {geminiConnected && (
                <button
                  type="button"
                  onClick={() => void handleClearKey("gemini")}
                  disabled={busyProvider === "gemini"}
                  className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-slate-400 bg-[var(--bg-panel)] text-slate-700 hover:bg-rose-50 hover:text-red-700 dark:border-slate-600 dark:text-slate-300 dark:hover:bg-rose-500/15 dark:hover:text-rose-400"
                  title="Clear Gemini key"
                  aria-label="Clear Gemini key"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              )}
            </div>

            {geminiConnected && (
              <GeminiKeyTest
                key={isSignedIn ? geminiMeta?.updated_at ?? "" : wallet.geminiKey}
                guestKey={isSignedIn ? "" : wallet.geminiKey.trim()}
                onSpendUsage={onSpendUsage}
              />
            )}

            <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <label
                htmlFor="gemini-budget-cap"
                className="text-slate-700 dark:text-slate-300"
              >
                Optional Budget Cap ($):
              </label>
              <input
                id="gemini-budget-cap"
                type="number"
                min="0"
                step="0.50"
                value={geminiCapDraft}
                onChange={(e) => {
                  const val = e.target.value;
                  setGeminiCapDraft(val);
                  if (!isSignedIn) {
                    onUpdateWallet((prev) => ({
                      ...prev,
                      geminiBudgetCapUsd: val,
                    }));
                  }
                }}
                placeholder="e.g. 5.00"
                className="w-24 rounded border border-slate-500 bg-[var(--bg-panel)] px-2 py-0.5 text-right tabular-nums text-slate-900 dark:text-slate-100"
              />
            </div>
          </div>

          {/* Row 2: OpenAI API Key */}
          <div className="rounded-lg border border-line bg-elevated p-3">
            <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <a
                  href={PROVIDER_LINKS.openaiKeys}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-0.5 font-semibold text-emerald-800 underline hover:text-emerald-900 dark:text-emerald-400 dark:hover:text-emerald-300"
                >
                  Get
                  <ExternalLink className="h-3 w-3" />
                </a>
                <span className="font-semibold text-slate-900 dark:text-slate-100">
                  OpenAI API Key:
                </span>
              </div>
              <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
                $5 prepaid API billing required
              </span>
            </div>

            {isSignedIn && openaiConnected && openaiMeta?.key_last4 && (
              <div className="mb-1.5 text-[11px] font-medium text-emerald-900 dark:text-emerald-300">
                Saved encrypted key ending in{" "}
                <code className="font-mono font-semibold">
                  ••••{openaiMeta.key_last4}
                </code>
              </div>
            )}

            <div className="relative flex flex-wrap items-center gap-1.5">
              <input
                type="password"
                name="openaiApiKey"
                aria-label="OpenAI API Key"
                value={openaiDraft}
                onChange={(e) => setOpenaiDraft(e.target.value)}
                placeholder={
                  isSignedIn && openaiConnected && openaiMeta?.key_last4
                    ? `Enter new key to replace ••••${openaiMeta.key_last4}`
                    : "Paste sk-... API key"
                }
                autoComplete="off"
                className="min-w-0 flex-1 rounded-md border border-slate-500 bg-[var(--bg-panel)] px-2.5 py-1.5 font-mono text-[11px] text-slate-900 placeholder:text-slate-500 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:placeholder:text-slate-400 dark:focus-visible:ring-sky-400"
              />
              <button
                type="button"
                onClick={() => void handleSaveKey("openai")}
                disabled={
                  busyProvider === "openai" ||
                  (!openaiDraft.trim() && !(isSignedIn && openaiConnected))
                }
                className="inline-flex h-7 shrink-0 items-center gap-1 rounded-md bg-[#047857] px-2.5 text-[11px] font-semibold text-white transition hover:bg-[#065F46] disabled:opacity-45 dark:bg-[#34D399] dark:text-[#022C22] dark:hover:bg-[#6EE7B7]"
              >
                {busyProvider === "openai" ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Check className="h-3 w-3" />
                )}
                {openaiConnected ? "Update" : "Connect"}
              </button>
              <SecurityTooltipBadge />
              {openaiConnected && (
                <button
                  type="button"
                  onClick={() => void handleClearKey("openai")}
                  disabled={busyProvider === "openai"}
                  className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-slate-400 bg-[var(--bg-panel)] text-slate-700 hover:bg-rose-50 hover:text-red-700 dark:border-slate-600 dark:text-slate-300 dark:hover:bg-rose-500/15 dark:hover:text-rose-400"
                  title="Clear OpenAI key"
                  aria-label="Clear OpenAI key"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              )}
            </div>

            <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <label
                htmlFor="openai-budget-cap"
                className="text-slate-700 dark:text-slate-300"
              >
                Optional Budget Cap ($):
              </label>
              <input
                id="openai-budget-cap"
                type="number"
                min="0"
                step="0.50"
                value={openaiCapDraft}
                onChange={(e) => {
                  const val = e.target.value;
                  setOpenaiCapDraft(val);
                  if (!isSignedIn) {
                    onUpdateWallet((prev) => ({
                      ...prev,
                      openaiBudgetCapUsd: val,
                    }));
                  }
                }}
                placeholder="e.g. 5.00"
                className="w-24 rounded border border-slate-500 bg-[var(--bg-panel)] px-2 py-0.5 text-right tabular-nums text-slate-900 dark:text-slate-100"
              />
            </div>
          </div>
        </div>

        {savedNotice && (
          <div className="rounded-md border border-emerald-400 bg-emerald-100 px-2.5 py-1.5 text-[11px] font-medium text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300">
            {savedNotice}
          </div>
        )}

        {errorNotice && (
          <div className="rounded-md border border-rose-400 bg-rose-100 px-2.5 py-1.5 text-[11px] font-medium text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
            {errorNotice}
          </div>
        )}

        {/* Prominent Mandatory Usage-Limit Disclaimer Banner */}
        <div
          role="note"
          className="rounded-lg border border-amber-400 bg-amber-50 p-3 text-[11px] leading-relaxed text-amber-950 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-200"
        >
          <div className="flex items-start gap-2">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700 dark:text-amber-300" />
            <div className="space-y-1.5">
              <p className="font-semibold">
                Important Billing &amp; Usage-Limit Disclaimer
              </p>
              <p>
                {APP_NAME} cannot check your external Google or OpenAI account
                balances. Set hard spend caps and disable auto-reload directly
                with your provider:
              </p>
              <ul className="list-disc space-y-1 pl-4">
                <li>
                  <strong>Google Gemini:</strong> Set limits at{" "}
                  <a
                    href={PROVIDER_LINKS.geminiSpend}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="font-semibold underline"
                  >
                    AI Studio Spend
                  </a>{" "}
                  (and review{" "}
                  <a
                    href={PROVIDER_LINKS.geminiBilling}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="underline"
                  >
                    Billing
                  </a>
                  ).
                </li>
                <li>
                  <strong>OpenAI API:</strong> Turn ON{" "}
                  <em>&ldquo;Enforce a hard limit&rdquo;</em> at{" "}
                  <a
                    href={PROVIDER_LINKS.openaiLimits}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="font-semibold underline"
                  >
                    Organization Limits
                  </a>{" "}
                  (and{" "}
                  <a
                    href={PROVIDER_LINKS.openaiBilling}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="underline"
                  >
                    Billing Overview
                  </a>
                  ).
                </li>
              </ul>
              <p className="text-[10px] opacity-90">
                {isSignedIn
                  ? "Encrypted account storage active: keys are stored encrypted with MultiFernet and never returned or logged."
                  : "Guest session notice: your API keys clear automatically when you close this browser tab."}
              </p>
            </div>
          </div>
        </div>
      </div>
    </ModalFrame>
  );
}
