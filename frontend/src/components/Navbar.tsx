/** Workspace utilities for BYOK, settings and the profile menu. */
import { OPEN_WALLET_EVENT } from "../utils/walletEvents";
import { useEffect, useRef, useState } from "react";
import {
  BarChart3,
  ChevronDown,
  LogIn,
  LogOut,
  Settings,
  User,
  UserPlus,
  Wallet,
} from "lucide-react";
import { STATS_NAV_LABEL } from "../config/brand";
import type {
  AuthUser,
  PricingCatalogResponse,
  UsageCostBreakdown,
  WalletKeysResponse,
} from "../types/api";
import {
  type ByokProvider,
  type ByokWalletState,
  getActiveProviderSpend,
} from "../utils/byokWallet";
import { formatUsd } from "../utils/chessHelpers";
import type { AuthModalMode } from "./AuthModal";
import { WalletPopover } from "./WalletPopover";

export type AppTab = "analysis" | "play_ai" | "puzzles" | "stats";

interface NavbarProps {
  authUser: AuthUser | null;
  onOpenAuth: (mode: AuthModalMode) => void;
  onSelectStats: () => void;
  onOpenSettings: () => void;
  onLogout: () => void;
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

export function Navbar({
  authUser,
  onOpenAuth,
  onSelectStats,
  onOpenSettings,
  onLogout,
  wallet,
  serverWalletKeys,
  onUpdateWallet,
  onSaveServerKey,
  onDeleteServerKey,
  pricingCatalog,
  onSpendUsage,
}: NavbarProps) {
  const [profileMenuOpen, setProfileMenuOpen] = useState(false);
  const [walletOpen, setWalletOpen] = useState(false);
  const profileRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const show = () => {
      setProfileMenuOpen(false);
      // Deferred so the click that asked for the Wallet is not treated as an outside click.
      window.setTimeout(() => setWalletOpen(true), 0);
    };
    window.addEventListener(OPEN_WALLET_EVENT, show);
    return () => window.removeEventListener(OPEN_WALLET_EVENT, show);
  }, []);

  useEffect(() => {
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (profileRef.current && !profileRef.current.contains(target)) {
        setProfileMenuOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setProfileMenuOpen(false);
      }
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  const activeSpend = getActiveProviderSpend(
    wallet,
    authUser ? serverWalletKeys : null,
  );
  const walletButtonClasses = activeSpend.connected
    ? "border-line-strong bg-best text-best-ink hover:border-ink-muted"
    : "border-line-strong bg-elevated text-ink hover:border-ink-muted hover:bg-interactive";

  const walletLabel = activeSpend.connected
    ? activeSpend.capUsd !== null
      ? `${formatUsd(activeSpend.spentUsd)} / ${formatUsd(activeSpend.capUsd)}`
      : `${formatUsd(activeSpend.spentUsd)} spent`
    : "Connect AI Key";

  const avatarInitials = authUser
    ? authUser.username.slice(0, 2).toUpperCase()
    : null;

  return (
    <div className="flex shrink-0 items-center justify-self-end gap-1 sm:gap-2">
      <div className="shrink-0">
        <button
          type="button"
          onClick={() => {
            setWalletOpen((v) => !v);
            setProfileMenuOpen(false);
          }}
          aria-haspopup="dialog"
          aria-expanded={walletOpen}
          aria-label={walletLabel}
          title={walletLabel}
          data-testid="wallet-button"
          className={`inline-flex h-9 min-w-9 items-center justify-center gap-1.5 whitespace-nowrap rounded-full border px-2 text-xs font-semibold tabular-nums transition min-[420px]:px-3 ${walletButtonClasses}`}
        >
          <Wallet className="h-3.5 w-3.5 shrink-0" />
          <span className="hidden max-w-36 truncate min-[420px]:inline">{walletLabel}</span>
        </button>

        <WalletPopover
          open={walletOpen}
          onClose={() => setWalletOpen(false)}
          authUser={authUser}
          wallet={wallet}
          serverWalletKeys={serverWalletKeys}
          onUpdateWallet={onUpdateWallet}
          onSaveServerKey={onSaveServerKey}
          onDeleteServerKey={onDeleteServerKey}
          pricingCatalog={pricingCatalog}
          onSpendUsage={onSpendUsage}
        />
      </div>
      <button
        type="button"
        aria-label="Settings"
        title="Settings"
        onClick={() => {
          setProfileMenuOpen(false);
          setWalletOpen(false);
          onOpenSettings();
        }}
        className="inline-flex size-9 shrink-0 items-center justify-center rounded-lg border border-line-strong bg-elevated transition hover:border-ink-muted hover:bg-interactive"
      >
        <Settings size={16} aria-hidden="true" />
      </button>
      <div ref={profileRef} className="relative">
        <button
          type="button"
          onClick={() => {
            setProfileMenuOpen((v) => !v);
            setWalletOpen(false);
          }}
          aria-label={authUser ? `Profile for ${authUser.username}` : "Guest / Sign In"}
          aria-haspopup="menu"
          aria-expanded={profileMenuOpen}
          data-testid="profile-menu-trigger"
          className="inline-flex size-9 items-center justify-center gap-1.5 rounded-lg border border-line-strong bg-elevated text-xs font-semibold transition hover:border-ink-muted hover:bg-interactive sm:w-auto sm:px-2 lg:w-9 lg:px-0 2xl:w-auto 2xl:px-2"
        >
          {authUser?.avatar_url ? (
            <img
              src={authUser.avatar_url}
              alt={authUser.username}
              className="h-6 w-6 shrink-0 rounded-full object-cover"
            />
          ) : (
            <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-sky-100 text-[10px] font-bold text-sky-900 dark:bg-sky-500/20 dark:text-sky-300">
              {avatarInitials ?? <User className="h-3.5 w-3.5" />}
            </span>
          )}
          <span className="hidden max-w-28 truncate sm:inline lg:hidden 2xl:inline">
            {authUser ? authUser.username : "Guest / Sign In"}
          </span>
          <ChevronDown className="hidden size-3.5 shrink-0 text-ink-muted sm:inline lg:hidden 2xl:inline" />
        </button>

        {profileMenuOpen && (
          <div
            role="menu"
            aria-label="User profile menu"
            className="absolute right-0 top-full z-50 mt-1.5 flex max-h-[calc(100dvh-4rem)] w-56 flex-col overflow-y-auto rounded-xl border border-line-strong bg-surface p-1.5 text-xs shadow-2xl"
          >
            {authUser ? (
              <div className="mb-1 border-b border-[var(--border-subtle)] px-2.5 py-2">
                <div className="truncate font-semibold text-slate-900 dark:text-slate-100">
                  {authUser.username}
                </div>
                <div className="truncate text-[11px] text-slate-600 dark:text-slate-400">
                  {authUser.is_admin ? "Administrator" : "Signed-in account"}
                </div>
              </div>
            ) : (
              <>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setProfileMenuOpen(false);
                    onOpenAuth("login");
                  }}
                  className="flex items-center gap-2 rounded-lg px-2.5 py-2 text-left font-semibold text-sky-800 transition hover:bg-sky-50 dark:text-sky-300 dark:hover:bg-sky-500/15"
                >
                  <LogIn className="h-3.5 w-3.5" />
                  <span>Sign In</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setProfileMenuOpen(false);
                    onOpenAuth("register");
                  }}
                  className="flex items-center gap-2 rounded-lg px-2.5 py-2 text-left font-medium text-slate-900 transition hover:bg-[var(--bg-hover)] dark:text-slate-100"
                >
                  <UserPlus className="h-3.5 w-3.5 text-emerald-700 dark:text-emerald-400" />
                  <span>Create Account</span>
                </button>
                <div className="my-1 border-t border-[var(--border-subtle)]" />
              </>
            )}

            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setProfileMenuOpen(false);
                onSelectStats();
              }}
              className="flex items-center gap-2 rounded-lg px-2.5 py-2 text-left font-medium text-slate-900 transition hover:bg-[var(--bg-hover)] dark:text-slate-100"
            >
              <BarChart3 className="h-3.5 w-3.5 text-sky-700 dark:text-sky-400" />
              <span>{STATS_NAV_LABEL}</span>
            </button>

            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setProfileMenuOpen(false);
                onOpenSettings();
              }}
              className="flex items-center gap-2 rounded-lg px-2.5 py-2 text-left font-medium text-slate-900 transition hover:bg-[var(--bg-hover)] dark:text-slate-100"
            >
              <Settings className="h-3.5 w-3.5 text-slate-600 dark:text-slate-400" />
              <span>Settings</span>
            </button>

            <div className="my-1 border-t border-[var(--border-subtle)]" />

            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setProfileMenuOpen(false);
                onLogout();
              }}
              className="flex items-center gap-2 rounded-lg px-2.5 py-2 text-left font-semibold text-red-700 transition hover:bg-rose-50 dark:text-rose-400 dark:hover:bg-rose-500/15"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span>{authUser ? "Log Out" : "Clear Guest Session"}</span>
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
