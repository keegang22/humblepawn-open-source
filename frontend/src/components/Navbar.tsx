/** Top app bar hosting the profile menu, support button, and BYOK wallet trigger/popover with outside-click dismissal. */
import { useEffect, useRef, useState } from "react";
import {
  BarChart3,
  ChevronDown,
  Heart,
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
  onOpenSupport: () => void;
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
}

export function Navbar({
  authUser,
  onOpenAuth,
  onSelectStats,
  onOpenSettings,
  onOpenSupport,
  onLogout,
  wallet,
  serverWalletKeys,
  onUpdateWallet,
  onSaveServerKey,
  onDeleteServerKey,
  pricingCatalog,
}: NavbarProps) {
  const [profileMenuOpen, setProfileMenuOpen] = useState(false);
  const [walletOpen, setWalletOpen] = useState(false);
  const profileRef = useRef<HTMLDivElement | null>(null);
  const walletRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (profileRef.current && !profileRef.current.contains(target)) {
        setProfileMenuOpen(false);
      }
      if (walletRef.current && !walletRef.current.contains(target)) {
        setWalletOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setProfileMenuOpen(false);
        setWalletOpen(false);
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
    ? "border-emerald-400 bg-emerald-100 text-emerald-900 hover:bg-emerald-200 dark:border-emerald-500/40 dark:bg-emerald-500/20 dark:text-emerald-300 dark:hover:bg-emerald-500/30"
    : "border-rose-400 bg-rose-100 text-rose-900 hover:bg-rose-200 dark:border-rose-500/40 dark:bg-rose-500/20 dark:text-rose-300 dark:hover:bg-rose-500/30";

  const walletLabel = activeSpend.connected
    ? activeSpend.capUsd !== null
      ? `${formatUsd(activeSpend.spentUsd)} / ${formatUsd(activeSpend.capUsd)}`
      : `${formatUsd(activeSpend.spentUsd)} spent`
    : "Connect AI Key";

  const avatarInitials = authUser
    ? authUser.username.slice(0, 2).toUpperCase()
    : null;

  return (
    <header className="flex h-14 shrink-0 items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-panel)] px-3 sm:px-4">
      {/* Left group: (1) User Profile Trigger + (2) Support the Project */}
      <div className="flex min-w-0 items-center gap-2.5 sm:gap-3">
        {/* 1. User Profile Trigger */}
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
            className="inline-flex h-9 items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2.5 text-xs font-semibold text-slate-900 transition hover:bg-[var(--bg-hover)] focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:focus-visible:ring-sky-400"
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
            <span className="max-w-[min(26vw,120px)] truncate sm:max-w-[180px]">
              {authUser ? authUser.username : "Guest / Sign In"}
            </span>
            <ChevronDown className="h-3.5 w-3.5 shrink-0 text-slate-600 dark:text-slate-400" />
          </button>

          {profileMenuOpen && (
            <div
              role="menu"
              aria-label="User profile menu"
              className="absolute left-0 top-full z-50 mt-1.5 flex w-56 flex-col rounded-xl border border-[var(--border-strong)] bg-[var(--bg-panel)] p-1.5 text-xs shadow-2xl"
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

        {/* 2. Support the Project (single-line medium pink button) */}
        <button
          type="button"
          aria-label="Support the Project"
          title="Support the Project"
          onClick={onOpenSupport}
          className="inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg bg-pink-700 px-3 text-xs font-semibold text-white shadow-xs transition hover:bg-pink-800 focus-visible:ring-2 focus-visible:ring-sky-700 dark:focus-visible:ring-sky-400"
        >
          <Heart className="h-3.5 w-3.5 shrink-0" />
          <span className="hidden md:inline">Support the Project</span>
        </button>
      </div>

      {/* 3. Top Right: Wallet Button + Attached Popover */}
      <div ref={walletRef} className="relative shrink-0">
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
          className={`inline-flex h-9 items-center gap-1.5 whitespace-nowrap rounded-full border px-3 text-xs font-semibold tabular-nums transition focus-visible:ring-2 focus-visible:ring-sky-700 dark:focus-visible:ring-sky-400 ${walletButtonClasses}`}
        >
          <Wallet className="h-3.5 w-3.5 shrink-0" />
          <span className="hidden max-w-[32vw] truncate min-[420px]:inline">{walletLabel}</span>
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
        />
      </div>
    </header>
  );
}
