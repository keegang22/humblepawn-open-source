/** Settings dialog for theme, linked chess accounts, Elo, browser history/backups, engine cache, and signed-in security actions. */
import { useEffect, useState, type FormEvent } from "react";
import {
  KeyRound,
  Loader2,
  LogIn,
  Moon,
  Save,
  Shield,
  Sliders,
  Sun,
  Trash2,
  UserPlus,
  X,
} from "lucide-react";
import {
  changeAuthPassword,
  deleteAuthAccount,
  updateAuthProfile,
} from "../api/client";
import type {
  AuthUser,
  ChessHistoryArchive,
  EloBand,
  SettingsUpdateRequest,
  UserSettingsResponse,
} from "../types/api";
import { formatUsd } from "../utils/chessHelpers";
import { downloadHistory, readChessHistory, saveChessHistory } from "../storage/chessHistory";
import { AuthChallenge, type AuthModalMode } from "./AuthModal";
import { EngineCacheSettingsSection } from "./EngineCacheSettingsSection";
import { LocalStorageBackupSection } from "./LocalStorageBackupSection";

export type ThemePreference = "dark" | "light";
type SettingsTab = "general" | "account";

interface SettingsModalProps {
  open: boolean;
  authUser: AuthUser | null;
  settings: UserSettingsResponse | null;
  currentTheme: ThemePreference;
  focusLinkedAccounts?: boolean;
  onClose: () => void;
  onSave: (
    payload: SettingsUpdateRequest,
    theme: ThemePreference,
  ) => Promise<void>;
  onOpenAuth: (mode: AuthModalMode) => void;
  onProfileUpdated: (user: AuthUser) => void;
  onAccountDeleted: () => void;
}

const ELO_BANDS: EloBand[] = [
  "<1000",
  "1000-1400",
  "1400-1800",
  "1800-2200",
  "2200+",
];

const DEFAULT_ELO_BY_BAND: Record<EloBand, number> = {
  "<1000": 850,
  "1000-1400": 1200,
  "1400-1800": 1600,
  "1800-2200": 2000,
  "2200+": 2350,
};

export function SettingsModal(props: SettingsModalProps) {
  if (!props.open) return null;
  // Keyed remount resets draft form state whenever account, saved settings, theme, or focus target changes.
  const resetKey = `${props.authUser?.user_id ?? "guest"}|${props.settings?.chesscom_username ?? ""}|${props.settings?.lichess_username ?? ""}|${props.settings?.target_elo_band ?? ""}|${props.settings?.user_elo ?? ""}|${props.currentTheme}|${props.focusLinkedAccounts ? "linked" : "all"}`;
  return (
    <SettingsModalDialog
      key={resetKey}
      authUser={props.authUser}
      settings={props.settings}
      currentTheme={props.currentTheme}
      focusLinkedAccounts={props.focusLinkedAccounts}
      onClose={props.onClose}
      onSave={props.onSave}
      onOpenAuth={props.onOpenAuth}
      onProfileUpdated={props.onProfileUpdated}
      onAccountDeleted={props.onAccountDeleted}
    />
  );
}

function SettingsModalDialog({
  authUser,
  settings,
  currentTheme,
  focusLinkedAccounts = false,
  onClose,
  onSave,
  onOpenAuth,
  onProfileUpdated,
  onAccountDeleted,
}: Omit<SettingsModalProps, "open">) {
  const [activeTab, setActiveTab] = useState<SettingsTab>("general");
  const [archives, setArchives] = useState<ChessHistoryArchive[]>([]);
  const [archiveBusy, setArchiveBusy] = useState(false);
  const [archiveError, setArchiveError] = useState("");

  useEffect(() => {
    void readChessHistory().then(setArchives).catch(() => setArchiveError("Browser history is unavailable."));
  }, []);

  async function keepHistory(userId: string) {
    setArchiveBusy(true);
    setArchiveError("");
    try {
      await saveChessHistory(userId);
      setArchives(await readChessHistory());
    } catch (err) {
      setArchiveError(err instanceof Error ? err.message : "Could not save history in this browser.");
    } finally {
      setArchiveBusy(false);
    }
  }

  // General & Linked Accounts state
  const [chesscomUsername, setChesscomUsername] = useState(
    settings?.chesscom_username ?? "",
  );
  const [lichessUsername, setLichessUsername] = useState(
    settings?.lichess_username ?? "",
  );
  const [targetEloBand, setTargetEloBand] = useState<EloBand>(
    settings?.target_elo_band ?? "1400-1800",
  );
  const [userElo, setUserElo] = useState(String(settings?.user_elo ?? 1500));
  const [themeDraft, setThemeDraft] = useState<ThemePreference>(currentTheme);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Account & Security state
  const [profileUsername, setProfileUsername] = useState(
    authUser?.username ?? "",
  );
  const [profileAvatarUrl, setProfileAvatarUrl] = useState(
    authUser?.avatar_url ?? "",
  );
  const [profileBusy, setProfileBusy] = useState(false);
  const [profileMessage, setProfileMessage] = useState<string | null>(null);
  const [profileError, setProfileError] = useState<string | null>(null);

  // Change password state
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmNewPassword, setConfirmNewPassword] = useState("");
  const [passwordBusy, setPasswordBusy] = useState(false);
  const [passwordChallenge, resetPasswordChallenge] = useState(0);
  const [passwordMessage, setPasswordMessage] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);

  // Delete account state
  const [deletePassword, setDeletePassword] = useState("");
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteChallenge, resetDeleteChallenge] = useState(0);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  useEffect(() => {
    if (!focusLinkedAccounts) return;
    setActiveTab("general");
    const el = document.getElementById("chesscom-user-input");
    el?.focus();
  }, [focusLinkedAccounts]);

  const handleSubmitGeneral = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);

    const parsedElo = Number.parseInt(userElo, 10);
    if (Number.isNaN(parsedElo) || parsedElo < 100 || parsedElo > 3500) {
      setError("Please enter an Elo rating between 100 and 3500.");
      return;
    }

    setSaving(true);
    try {
      await onSave(
        {
          chesscom_username: chesscomUsername.trim(),
          lichess_username: lichessUsername.trim(),
          target_elo_band: targetEloBand,
          user_elo: parsedElo,
        },
        themeDraft,
      );
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save settings.");
    } finally {
      setSaving(false);
    }
  };

  const handleSaveProfile = async (e: FormEvent) => {
    e.preventDefault();
    setProfileError(null);
    setProfileMessage(null);
    setProfileBusy(true);
    try {
      const res = await updateAuthProfile({
        username: profileUsername.trim(),
        avatar_url: profileAvatarUrl.trim() || null,
      });
      if (res.user) {
        onProfileUpdated(res.user);
        setProfileUsername(res.user.username);
        setProfileAvatarUrl(res.user.avatar_url ?? "");
        setProfileMessage("Profile updated.");
      }
    } catch (err) {
      setProfileError(
        err instanceof Error ? err.message : "Failed to update profile.",
      );
    } finally {
      setProfileBusy(false);
    }
  };

  const handleChangePassword = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setPasswordError(null);
    setPasswordMessage(null);

    if (!currentPassword || !newPassword) {
      setPasswordError("Enter both your current and new password.");
      return;
    }
    if (newPassword.length < 12) {
      setPasswordError("New password must be at least 12 characters long.");
      return;
    }
    if (newPassword !== confirmNewPassword) {
      setPasswordError("New passwords do not match.");
      return;
    }

    const altcha = String(new FormData(e.currentTarget).get("altcha") ?? "");
    if (!altcha) {
      setPasswordError("Complete the bot check before proceeding.");
      return;
    }
    setPasswordBusy(true);
    try {
      await changeAuthPassword({
        current_password: currentPassword,
        new_password: newPassword,
        altcha,
      });
      setCurrentPassword("");
      setNewPassword("");
      setConfirmNewPassword("");
      setPasswordMessage("Password updated successfully.");
    } catch (err) {
      setPasswordError(
        err instanceof Error ? err.message : "Failed to change password.",
      );
    } finally {
      setPasswordBusy(false);
      resetPasswordChallenge((value) => value + 1);
    }
  };

  const handleDeleteAccount = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setDeleteError(null);
    if (!deletePassword) {
      setDeleteError("Enter your password to confirm permanent deletion.");
      return;
    }
    const altcha = String(new FormData(e.currentTarget).get("altcha") ?? "");
    if (!altcha) {
      setDeleteError("Complete the bot check before proceeding.");
      return;
    }
    setDeleteBusy(true);
    try {
      // Preserve a local browser archive before irreversible server-side account deletion.
      if (authUser) await saveChessHistory(authUser.user_id);
      await deleteAuthAccount({ password: deletePassword, altcha });
      setDeletePassword("");
      onAccountDeleted();
      onClose();
    } catch (err) {
      setDeleteError(
        err instanceof Error ? err.message : "Failed to delete account.",
      );
    } finally {
      setDeleteBusy(false);
      resetDeleteChallenge((value) => value + 1);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="settings-modal-title"
      onClick={onClose}
    >
      <div
        className="flex max-h-[88vh] w-full max-w-lg flex-col rounded-xl border border-[var(--border-strong)] bg-[var(--bg-panel)] p-5 text-slate-900 shadow-2xl dark:text-slate-100"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-3 flex items-center justify-between border-b border-[var(--border-subtle)] pb-3">
          <div>
            <h2
              id="settings-modal-title"
              className="text-base font-semibold text-slate-900 dark:text-slate-100"
            >
              Settings
            </h2>
            <p className="text-xs text-slate-600 dark:text-slate-400">
              Appearance, linked chess accounts, rating calibration, and account
              security.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1.5 text-slate-600 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
            aria-label="Close settings"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Settings Tab Switcher */}
        <div
          role="tablist"
          aria-label="Settings sections"
          className="mb-4 grid grid-cols-2 gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-1"
        >
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "general"}
            onClick={() => setActiveTab("general")}
            className={`inline-flex items-center justify-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-semibold transition ${
              activeTab === "general"
                ? "bg-blue-700 text-white shadow-xs dark:bg-blue-600"
                : "text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
            }`}
          >
            <Sliders className="h-3.5 w-3.5" />
            General &amp; Accounts
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "account"}
            onClick={() => setActiveTab("account")}
            className={`inline-flex items-center justify-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-semibold transition ${
              activeTab === "account"
                ? "bg-blue-700 text-white shadow-xs dark:bg-blue-600"
                : "text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
            }`}
          >
            <Shield className="h-3.5 w-3.5" />
            Account &amp; Security
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto pr-0.5">
          <details className="mb-4 rounded-lg border border-[var(--border-subtle)] p-3 text-sm">
            <summary className="cursor-pointer font-semibold">Browser chess history</summary>
            <div className="mt-3 space-y-2">
              <p>Keep a browser copy of your games, Analysis, Stats, and Puzzles so you can access them after signing out.</p>
              {authUser && <button type="button" disabled={archiveBusy} className="underline" onClick={() => void keepHistory(authUser.user_id)}>Save current history to this browser</button>}
              {archiveError && <p role="alert">{archiveError}</p>}
              {archives.map((archive) => (
                <details key={archive.user_id} className="rounded-lg bg-[var(--bg-elevated)] p-2">
                  <summary className="cursor-pointer">{archive.username} · {archive.games.length} games · {archive.drills.length} puzzles</summary>
                  <p className="mt-2">{archive.stats.total_games_analyzed} games analyzed. Saved {new Date(archive.archived_at).toLocaleString()}.</p>
                  <button type="button" className="mt-2 underline" onClick={() => downloadHistory(archive)}>Download backup</button>
                  <ul className="mt-2 space-y-2">
                    {archive.games.map((game) => (
                      <li key={String(game.game_id)}>
                        <details>
                          <summary className="cursor-pointer">{String(game.white ?? "White")} vs {String(game.black ?? "Black")}</summary>
                          <pre className="whitespace-pre-wrap text-xs">{String(game.pgn ?? "")}</pre>
                        </details>
                      </li>
                    ))}
                  </ul>
                </details>
              ))}
            </div>
          </details>
          <LocalStorageBackupSection
            isSignedIn={Boolean(authUser)}
            onHistoryImported={() => {
              void readChessHistory().then(setArchives).catch(() => setArchiveError("Browser history is unavailable."));
            }}
          />
          {activeTab === "general" ? (
            <>
              <EngineCacheSettingsSection />
              <form onSubmit={handleSubmitGeneral} className="space-y-4">
              {/* Appearance (Dark / Light Mode) */}
              <div className="space-y-1.5">
                <span className="block text-xs font-semibold text-slate-700 dark:text-slate-300">
                  Appearance
                </span>
                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => setThemeDraft("dark")}
                    aria-pressed={themeDraft === "dark"}
                    className={`inline-flex items-center justify-center gap-1.5 rounded-lg border px-3 py-2 text-xs font-semibold transition ${
                      themeDraft === "dark"
                        ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300"
                        : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
                    }`}
                  >
                    <Moon className="h-3.5 w-3.5" />
                    Dark Mode
                  </button>
                  <button
                    type="button"
                    onClick={() => setThemeDraft("light")}
                    aria-pressed={themeDraft === "light"}
                    className={`inline-flex items-center justify-center gap-1.5 rounded-lg border px-3 py-2 text-xs font-semibold transition ${
                      themeDraft === "light"
                        ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300"
                        : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
                    }`}
                  >
                    <Sun className="h-3.5 w-3.5" />
                    Light Mode
                  </button>
                </div>
                <p className="text-[10px] text-slate-600 dark:text-slate-400">
                  Theme preference saves to browser storage when you click Save
                  Settings.
                </p>
              </div>

              {/* Linked Chess Accounts */}
              <div
                id="settings-linked-accounts"
                className="space-y-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3"
              >
                <div className="text-xs font-semibold text-slate-900 dark:text-slate-100">
                  Linked Chess Accounts
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="chesscom-user-input"
                    className="block text-xs font-medium text-slate-700 dark:text-slate-300"
                  >
                    Chess.com Username
                  </label>
                  <input
                    id="chesscom-user-input"
                    type="text"
                    value={chesscomUsername}
                    onChange={(e) => setChesscomUsername(e.target.value)}
                    placeholder="e.g. hikaru"
                    className="w-full rounded-lg border border-slate-500 bg-[var(--bg-panel)] px-3 py-2 text-sm text-slate-900 placeholder:text-slate-500 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:placeholder:text-slate-400 dark:focus-visible:ring-sky-400"
                  />
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="lichess-user-input"
                    className="block text-xs font-medium text-slate-700 dark:text-slate-300"
                  >
                    Lichess Username
                  </label>
                  <input
                    id="lichess-user-input"
                    type="text"
                    value={lichessUsername}
                    onChange={(e) => setLichessUsername(e.target.value)}
                    placeholder="e.g. DrNykterstein"
                    className="w-full rounded-lg border border-slate-500 bg-[var(--bg-panel)] px-3 py-2 text-sm text-slate-900 placeholder:text-slate-500 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:placeholder:text-slate-400 dark:focus-visible:ring-sky-400"
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <label
                    htmlFor="elo-band-select"
                    className="block text-xs font-medium text-slate-700 dark:text-slate-300"
                  >
                    Target Elo Band
                  </label>
                  <select
                    id="elo-band-select"
                    value={targetEloBand}
                    onChange={(e) => {
                      const band = e.target.value as EloBand;
                      setTargetEloBand(band);
                      setUserElo(String(DEFAULT_ELO_BY_BAND[band]));
                    }}
                    className="w-full rounded-lg border border-slate-500 bg-[var(--bg-elevated)] px-3 py-2 text-sm text-slate-900 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:focus-visible:ring-sky-400"
                  >
                    {ELO_BANDS.map((band) => (
                      <option key={band} value={band}>
                        {band}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="space-y-1.5">
                  <label
                    htmlFor="user-elo-input"
                    className="block text-xs font-medium text-slate-700 dark:text-slate-300"
                  >
                    Your Rating (Elo)
                  </label>
                  <input
                    id="user-elo-input"
                    type="number"
                    min={100}
                    max={3500}
                    value={userElo}
                    onChange={(e) => setUserElo(e.target.value)}
                    className="w-full rounded-lg border border-slate-500 bg-[var(--bg-elevated)] px-3 py-2 text-sm tabular-nums text-slate-900 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:focus-visible:ring-sky-400"
                  />
                  <p className="text-[10px] text-slate-600 dark:text-slate-400">
                    Your own rating. Calibrates coach explanations and Maia
                    analysis to your level. It does not set the Play AI bot's
                    strength — choose that per match in Play AI setup.
                  </p>
                </div>
              </div>

              {settings && (
                <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3 text-xs">
                  <div className="mb-1.5 font-medium text-slate-700 dark:text-slate-300">
                    Server API Spend Guardrails (UTC)
                  </div>
                  <div className="flex items-center justify-between text-slate-600 dark:text-slate-400">
                    <span>Daily spend</span>
                    <span className="font-medium tabular-nums text-slate-900 dark:text-slate-100">
                      {formatUsd(settings.daily_spend_usd)} /{" "}
                      {formatUsd(settings.daily_spend_cap_usd)}
                    </span>
                  </div>
                  <div className="mt-1 flex items-center justify-between text-slate-600 dark:text-slate-400">
                    <span>Monthly spend</span>
                    <span className="font-medium tabular-nums text-slate-900 dark:text-slate-100">
                      {formatUsd(settings.monthly_spend_usd)} /{" "}
                      {formatUsd(settings.monthly_spend_cap_usd)}
                    </span>
                  </div>
                </div>
              )}

              {error && (
                <div className="rounded-lg border border-rose-400 bg-rose-100 px-3 py-2 text-xs text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
                  {error}
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={onClose}
                  className="rounded-lg border border-[var(--border-subtle)] px-3.5 py-2 text-xs font-medium text-slate-700 transition hover:bg-[var(--bg-hover)] dark:text-slate-300"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={saving}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-blue-700 px-4 py-2 text-xs font-semibold text-white transition hover:bg-blue-800 disabled:opacity-60 dark:bg-blue-600 dark:hover:bg-blue-500"
                >
                  {saving ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Save className="h-3.5 w-3.5" />
                  )}
                  Save Settings
                </button>
              </div>
            </form>
            </>
          ) : !authUser ? (
            <div className="space-y-4 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-4 text-xs">
              <div>
                <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                  You are browsing in Guest Mode
                </h3>
                <p className="mt-1 leading-relaxed text-slate-600 dark:text-slate-400">
                  Sign in or create an account to isolate your
                  game history, Stats, and Puzzles, and store encrypted BYOK API
                  keys across browser sessions.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    onOpenAuth("login");
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-blue-700 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-blue-800 dark:bg-blue-600 dark:hover:bg-blue-500"
                >
                  <LogIn className="h-3.5 w-3.5" />
                  Sign In
                </button>
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    onOpenAuth("register");
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-panel)] px-3.5 py-2 text-xs font-semibold text-slate-900 transition hover:bg-[var(--bg-hover)] dark:text-slate-100"
                >
                  <UserPlus className="h-3.5 w-3.5" />
                  Create Account
                </button>
              </div>
            </div>
          ) : (
            <div className="space-y-4">
              {/* Profile Details */}
              <form
                onSubmit={handleSaveProfile}
                className="space-y-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3.5"
              >
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-semibold text-slate-900 dark:text-slate-100">
                    Profile Details
                  </h3>
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="profile-username-input"
                    className="block text-xs font-medium text-slate-700 dark:text-slate-300"
                  >
                    Username
                  </label>
                  <input
                    id="profile-username-input"
                    type="text"
                    value={profileUsername}
                    onChange={(e) => setProfileUsername(e.target.value)}
                    className="w-full rounded-lg border border-slate-500 bg-[var(--bg-panel)] px-3 py-1.5 text-sm text-slate-900 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:focus-visible:ring-sky-400"
                  />
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="profile-avatar-input"
                    className="block text-xs font-medium text-slate-700 dark:text-slate-300"
                  >
                    Avatar URL (optional)
                  </label>
                  <input
                    id="profile-avatar-input"
                    type="url"
                    value={profileAvatarUrl}
                    onChange={(e) => setProfileAvatarUrl(e.target.value)}
                    placeholder="https://example.com/avatar.png"
                    className="w-full rounded-lg border border-slate-500 bg-[var(--bg-panel)] px-3 py-1.5 text-sm text-slate-900 placeholder:text-slate-500 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:placeholder:text-slate-400 dark:focus-visible:ring-sky-400"
                  />
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <button
                    type="submit"
                    disabled={profileBusy}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-blue-700 px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-blue-800 disabled:opacity-55 dark:bg-blue-600 dark:hover:bg-blue-500"
                  >
                    {profileBusy ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Save className="h-3.5 w-3.5" />
                    )}
                    Save Profile
                  </button>
                </div>

                {profileMessage && (
                  <div className="rounded-md border border-emerald-400 bg-emerald-100 px-2.5 py-1.5 text-xs text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300">
                    {profileMessage}
                  </div>
                )}
                {profileError && (
                  <div className="rounded-md border border-rose-400 bg-rose-100 px-2.5 py-1.5 text-xs text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
                    {profileError}
                  </div>
                )}
              </form>

              {/* Change Password */}
              <form
                onSubmit={handleChangePassword}
                className="space-y-2.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3.5"
              >
                <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-900 dark:text-slate-100">
                  <KeyRound className="h-3.5 w-3.5 text-sky-700 dark:text-sky-400" />
                  <span>Change Password</span>
                </div>

                <input
                  type="password"
                  name="currentPassword"
                  aria-label="Current password"
                  autoComplete="current-password"
                  value={currentPassword}
                  onChange={(e) => setCurrentPassword(e.target.value)}
                  placeholder="Current password"
                  className="w-full rounded-lg border border-slate-500 bg-[var(--bg-panel)] px-3 py-1.5 text-sm text-slate-900 placeholder:text-slate-500 dark:text-slate-100 dark:placeholder:text-slate-400"
                />
                <div className="grid grid-cols-2 gap-2">
                  <input
                    type="password"
                    name="newPassword"
                    aria-label="New password"
                    autoComplete="new-password"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    placeholder="New password (12+)"
                    className="w-full rounded-lg border border-slate-500 bg-[var(--bg-panel)] px-3 py-1.5 text-sm text-slate-900 placeholder:text-slate-500 dark:text-slate-100 dark:placeholder:text-slate-400"
                  />
                  <input
                    type="password"
                    name="confirmPassword"
                    aria-label="Confirm new password"
                    autoComplete="new-password"
                    value={confirmNewPassword}
                    onChange={(e) => setConfirmNewPassword(e.target.value)}
                    placeholder="Confirm new"
                    className="w-full rounded-lg border border-slate-500 bg-[var(--bg-panel)] px-3 py-1.5 text-sm text-slate-900 placeholder:text-slate-500 dark:text-slate-100 dark:placeholder:text-slate-400"
                  />
                </div>

                <AuthChallenge key={passwordChallenge} />
                {passwordMessage && (
                  <div className="rounded-md border border-emerald-400 bg-emerald-100 px-2.5 py-1.5 text-xs text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300">
                    {passwordMessage}
                  </div>
                )}
                {passwordError && (
                  <div className="rounded-md border border-rose-400 bg-rose-100 px-2.5 py-1.5 text-xs text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
                    {passwordError}
                  </div>
                )}

                <div className="flex justify-end">
                  <button
                    type="submit"
                    disabled={passwordBusy}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-panel)] px-3 py-1.5 text-xs font-semibold text-slate-900 transition hover:bg-[var(--bg-hover)] disabled:opacity-55 dark:text-slate-100"
                  >
                    {passwordBusy && (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    )}
                    Update Password
                  </button>
                </div>
              </form>

              {/* Permanent Account Deletion */}
              <form
                onSubmit={handleDeleteAccount}
                className="space-y-2.5 rounded-lg border border-rose-400 bg-rose-50/70 p-3.5 dark:border-rose-500/40 dark:bg-rose-500/10"
              >
                <div className="flex items-center gap-1.5 text-xs font-semibold text-rose-900 dark:text-rose-300">
                  <Trash2 className="h-3.5 w-3.5" />
                  <span>Delete Account</span>
                </div>
                <p className="text-[11px] leading-relaxed text-rose-900/90 dark:text-rose-200/90">
                  Permanently removes your account and server data. A copy of your chess history stays in this browser.
                </p>
                <AuthChallenge key={deleteChallenge} />
                <div className="flex items-center gap-2">
                  <input
                    type="password"
                    name="verifyDeletion" autoComplete="current-password"
                  aria-label="Password to confirm account deletion"
                    value={deletePassword}
                    onChange={(e) => setDeletePassword(e.target.value)}
                    placeholder="Enter password to confirm"
                    className="min-w-0 flex-1 rounded-lg border border-rose-400 bg-[var(--bg-panel)] px-3 py-1.5 text-xs text-slate-900 placeholder:text-slate-500 dark:border-rose-500/50 dark:text-slate-100 dark:placeholder:text-slate-400"
                  />
                  <button
                    type="submit"
                    disabled={deleteBusy || !deletePassword}
                    data-testid="delete-account-btn"
                    className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-red-800 disabled:opacity-45 dark:bg-red-600 dark:hover:bg-red-500"
                  >
                    {deleteBusy ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Trash2 className="h-3.5 w-3.5" />
                    )}
                    Delete Account
                  </button>
                </div>
                {deleteError && (
                  <div className="rounded-md border border-rose-500 bg-rose-100 px-2.5 py-1.5 text-xs text-rose-950 dark:bg-rose-500/20 dark:text-rose-200">
                    {deleteError}
                  </div>
                )}
              </form>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
