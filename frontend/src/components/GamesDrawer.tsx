/** Analysis-only Games Library, with shared workspace navigation and legal links. */
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import {
  CheckCircle2,
  ClipboardPaste,
  CloudDownload,
  Crown,
  Dumbbell,
  Globe,
  History,
  Loader2,
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  Play,
  RefreshCw,
  Search,
  Settings,
  BarChart3,
  Swords,
  X,
} from "lucide-react";
import {
  ANALYSIS_NAV_LABEL,
  ANALYZE_ACTION_LABEL,
  NON_AFFILIATION_NOTICE,
  PLAY_AI_NAV_LABEL,
  PUZZLES_NAV_LABEL,
  SOURCE_CODE_URL,
  STATS_NAV_LABEL,
} from "../config/brand";
import type {
  AnalyzeProgressEvent,
  GameListItem,
  RemoteGamePreview,
  Side,
} from "../types/api";
import { formatAccuracy, formatShortDate } from "../utils/chessHelpers";
import type { LegalModalTab } from "./LegalModal";
import type { AppTab } from "./Navbar";

export type DrawerTab = "my_games" | "chesscom" | "lichess" | "pgn";

interface AnalysisJobState {
  gameId: string;
  gameLabel: string;
  phase: "starting" | "fast_pass_progress" | "focused_pass_progress";
  completed: number;
  total: number;
  percent: number;
}

interface GamesDrawerProps {
  open: boolean;
  onToggleOpen: () => void;
  onCloseMobile: () => void;
  activeAppTab: AppTab;
  onSelectAppTab: (tab: AppTab) => void;
  onOpenSettingsLinkedAccounts: () => void;
  onOpenPastePgnModal: () => void;
  onOpenLegalModal: (tab: LegalModalTab) => void;
  localGames: GameListItem[];
  localLoading: boolean;
  selectedGameId: string | null;
  onRefreshGames: () => Promise<void>;
  onLoadMore?: () => Promise<void>;
  onSelectLocalGame: (gameId: string) => void;
  onAnalyzeExistingGame: (gameId: string, label: string) => void;
  chesscomDefaultUsername: string;
  lichessDefaultUsername: string;
  onFetchRemote: (
    platform: "chesscom" | "lichess",
    username: string,
  ) => Promise<RemoteGamePreview[]>;
  onImportAndAnalyzeRemote: (game: RemoteGamePreview, username: string) => void;
  onImportAndAnalyzePgn: (
    pgn: string,
    userColor: Side | null,
    analyzeNow: boolean,
  ) => Promise<void>;
  analysisJob: AnalysisJobState | null;
  onCancelAnalysis: () => void;
  drawerError: string | null;
  onClearError: () => void;
}

const PRIMARY_NAV_ITEMS: { id: AppTab; label: string; icon: typeof Crown }[] = [
  { id: "analysis", label: ANALYSIS_NAV_LABEL, icon: Crown },
  { id: "play_ai", label: PLAY_AI_NAV_LABEL, icon: Swords },
  { id: "puzzles", label: PUZZLES_NAV_LABEL, icon: Dumbbell },
  { id: "stats", label: STATS_NAV_LABEL, icon: BarChart3 },
];

const DESKTOP_NAV_QUERY = "(min-width: 1024px)";
const DOCKED_DRAWER_QUERY = "(min-width: 1280px)";
const GAMES_LIBRARY_ID = "games-library";

function isDrawerDocked() {
  return window.matchMedia(DOCKED_DRAWER_QUERY).matches;
}

function subscribeToDockedDrawer(listener: () => void) {
  const docked = window.matchMedia(DOCKED_DRAWER_QUERY);
  docked.addEventListener("change", listener);
  return () => docked.removeEventListener("change", listener);
}

export function PrimaryNavigation({
  activeAppTab,
  onSelectAppTab,
}: Pick<GamesDrawerProps, "activeAppTab" | "onSelectAppTab">) {
  const [menuOpen, setMenuOpen] = useState(false);
  const navRef = useRef<HTMLElement>(null);
  const menuTriggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!menuOpen) return;
    const desktop = window.matchMedia(DESKTOP_NAV_QUERY);
    const closeMenu = () => setMenuOpen(false);
    const onPointerDown = (event: PointerEvent) => {
      if (!navRef.current?.contains(event.target as Node)) closeMenu();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      closeMenu();
      menuTriggerRef.current?.focus();
    };
    desktop.addEventListener("change", closeMenu);
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      desktop.removeEventListener("change", closeMenu);
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [menuOpen]);

  return (
    <nav ref={navRef} aria-label="Primary navigation" className="relative justify-self-start lg:justify-self-center">
      <button
        ref={menuTriggerRef}
        type="button"
        aria-label="Open navigation menu"
        aria-expanded={menuOpen}
        aria-controls="primary-destinations"
        onClick={() => setMenuOpen((open) => !open)}
        className="inline-flex h-11 w-10 items-center justify-center rounded-lg hover:bg-interactive lg:hidden"
      >
        <Menu size={20} aria-hidden="true" />
      </button>
      <div
        id="primary-destinations"
        className={`${menuOpen ? "flex" : "hidden"} absolute left-0 top-full mt-1 w-44 flex-col gap-1 rounded-xl border border-line-strong bg-surface p-1.5 shadow-xl lg:static lg:mt-0 lg:flex lg:w-auto lg:flex-row lg:border-0 lg:bg-transparent lg:p-0 lg:shadow-none`}
      >
        {PRIMARY_NAV_ITEMS.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            title={label}
            aria-current={activeAppTab === id ? "page" : undefined}
            onClick={() => {
              onSelectAppTab(id);
              if (menuOpen) {
                setMenuOpen(false);
                menuTriggerRef.current?.focus();
              }
            }}
            className={`inline-flex min-h-11 items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 text-sm font-semibold lg:min-h-9 ${
              activeAppTab === id
                ? "bg-action text-action-ink hover:ring-1 hover:ring-focus"
                : "text-ink-secondary hover:bg-interactive hover:text-ink"
            }`}
          >
            <Icon className="size-4 shrink-0" aria-hidden="true" />
            {label}
          </button>
        ))}
      </div>
    </nav>
  );
}

const DRAWER_TABS: { id: DrawerTab; label: string; icon: typeof History }[] = [
  { id: "my_games", label: "Recent", icon: History },
  { id: "chesscom", label: "Chess.com", icon: Globe },
  { id: "lichess", label: "Lichess", icon: CloudDownload },
  { id: "pgn", label: "Paste PGN", icon: ClipboardPaste },
];

function formatAnalysisPhase(
  phase: AnalysisJobState["phase"] | AnalyzeProgressEvent["event"],
): string {
  if (phase === "fast_pass_progress") return "Pass 1: Fast scan";
  if (phase === "focused_pass_progress") return "Pass 2: Deep MultiPV";
  return "Preparing Stockfish 19...";
}

export function GamesDrawer({
  open,
  onToggleOpen,
  onCloseMobile,
  activeAppTab,
  onOpenSettingsLinkedAccounts,
  onOpenPastePgnModal,
  localGames,
  localLoading,
  selectedGameId,
  onRefreshGames,
  onLoadMore,
  onSelectLocalGame,
  onAnalyzeExistingGame,
  chesscomDefaultUsername,
  lichessDefaultUsername,
  onFetchRemote,
  onImportAndAnalyzeRemote,
  onImportAndAnalyzePgn,
  analysisJob,
  onCancelAnalysis,
  drawerError,
  onClearError,
}: GamesDrawerProps) {
  const [activeLibraryTab, setActiveLibraryTab] = useState<DrawerTab>("my_games");
  const [refreshingLinked, setRefreshingLinked] = useState(false);

  // Chess.com tab state
  const [chesscomDraft, setChesscomDraft] = useState<string | null>(null);
  const [chesscomGames, setChesscomGames] = useState<RemoteGamePreview[]>([]);
  const [chesscomLoading, setChesscomLoading] = useState(false);
  const [chesscomFetchedOnce, setChesscomFetchedOnce] = useState(false);
  const chesscomUser = chesscomDraft ?? chesscomDefaultUsername;

  // Lichess tab state
  const [lichessDraft, setLichessDraft] = useState<string | null>(null);
  const [lichessGames, setLichessGames] = useState<RemoteGamePreview[]>([]);
  const [lichessLoading, setLichessLoading] = useState(false);
  const [lichessFetchedOnce, setLichessFetchedOnce] = useState(false);
  const lichessUser = lichessDraft ?? lichessDefaultUsername;

  // Inline Paste PGN tab state
  const [pgnText, setPgnText] = useState("");
  const [pgnColor, setPgnColor] = useState<"auto" | Side>("auto");
  const [pgnSubmitting, setPgnSubmitting] = useState(false);

  const isAnalyzing = analysisJob !== null;
  const isOverlay = !useSyncExternalStore(subscribeToDockedDrawer, isDrawerDocked);
  const showPanel = open && activeAppTab === "analysis";
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDialogElement>(null);
  const collapseRef = useRef<HTMLButtonElement>(null);
  const focusOnOpen = useRef(false);

  useLayoutEffect(() => {
    const panel = panelRef.current;
    if (!panel) return;
    const wasModal = panel.matches(":modal");
    const hadFocus = panel.contains(document.activeElement);
    if (wasModal && (!showPanel || !isOverlay)) panel.close();

    if (!showPanel) {
      panel.removeAttribute("open");
      if (wasModal || hadFocus) triggerRef.current?.focus({ preventScroll: true });
    } else if (isOverlay) {
      if (!wasModal) {
        panel.removeAttribute("open");
        panel.showModal();
      }
    } else {
      panel.setAttribute("open", "");
      if (wasModal || focusOnOpen.current) collapseRef.current?.focus({ preventScroll: true });
    }
    focusOnOpen.current = false;
  }, [showPanel, isOverlay]);

  const handleRefreshClick = async () => {
    setRefreshingLinked(true);
    try {
      await onRefreshGames();
    } finally {
      setRefreshingLinked(false);
    }
  };

  const handleFetchPlatform = async (platform: "chesscom" | "lichess") => {
    const username = (platform === "chesscom" ? chesscomUser : lichessUser).trim();
    if (!username) return;
    onClearError();
    if (platform === "chesscom") {
      setChesscomLoading(true);
      try {
        const games = await onFetchRemote("chesscom", username);
        setChesscomGames(games);
        setChesscomFetchedOnce(true);
      } catch {
        // Error surfaced via drawerError prop from App
      } finally {
        setChesscomLoading(false);
      }
    } else {
      setLichessLoading(true);
      try {
        const games = await onFetchRemote("lichess", username);
        setLichessGames(games);
        setLichessFetchedOnce(true);
      } catch {
        // Error surfaced via drawerError prop from App
      } finally {
        setLichessLoading(false);
      }
    }
  };

  const handlePgnSubmit = async (analyzeNow: boolean) => {
    const trimmed = pgnText.trim();
    if (!trimmed) return;
    onClearError();
    setPgnSubmitting(true);
    try {
      await onImportAndAnalyzePgn(
        trimmed,
        pgnColor === "auto" ? null : pgnColor,
        analyzeNow,
      );
      setPgnText("");
      setActiveLibraryTab("my_games");
    } catch {
      // Error surfaced via drawerError
    } finally {
      setPgnSubmitting(false);
    }
  };

  const renderRemoteList = (
    platform: "chesscom" | "lichess",
    username: string,
    setUsername: (val: string) => void,
    games: RemoteGamePreview[],
    loading: boolean,
    fetchedOnce: boolean,
    placeholder: string,
  ) => (
    <div className="flex h-full flex-col">
      <form
        className="flex gap-1.5 p-3 pb-2"
        onSubmit={(e) => {
          e.preventDefault();
          void handleFetchPlatform(platform);
        }}
      >
        <input
          type="text"
          name={`${platform}Username`}
          aria-label={`${platform === "lichess" ? "Lichess" : "Chess.com"} username`}
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          placeholder={placeholder}
          className="min-w-0 flex-1 rounded-lg border border-slate-500 bg-[var(--bg-elevated)] px-2.5 py-1.5 text-xs text-slate-900 placeholder:text-slate-500 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:placeholder:text-slate-400 dark:focus-visible:ring-sky-400"
        />
        <button
          type="submit"
          disabled={loading || !username.trim()}
          className="inline-flex shrink-0 items-center gap-1 rounded-lg bg-blue-700 px-2.5 py-1.5 text-xs font-semibold text-white transition hover:bg-blue-800 disabled:opacity-50 dark:bg-blue-600 dark:hover:bg-blue-500"
        >
          {loading ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Search className="h-3.5 w-3.5" />
          )}
          Fetch
        </button>
      </form>

      <div className="flex-1 space-y-2 overflow-y-auto px-3 pb-3">
        {loading ? (
          <div className="flex items-center justify-center gap-2 py-8 text-xs text-slate-600 dark:text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin" />
            Fetching recent games...
          </div>
        ) : games.length === 0 ? (
          <div className="rounded-lg border border-dashed border-[var(--border-subtle)] p-4 text-center text-xs text-slate-600 dark:text-slate-400">
            {fetchedOnce
              ? `No games found for "${username.trim()}".`
              : `Enter a ${platform === "chesscom" ? "Chess.com" : "Lichess"} username and click Fetch.`}
          </div>
        ) : (
          games.map((g) => (
            <div
              key={g.game_id}
              className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-2.5 transition hover:border-[var(--border-strong)]"
            >
              <div className="min-w-0">
                <div className="truncate text-xs font-semibold text-slate-900 dark:text-slate-100">
                  {g.white}{" "}
                  <span className="text-slate-600 dark:text-slate-400">vs</span>{" "}
                  {g.black}
                </div>
                <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-600 dark:text-slate-400">
                  <span className="rounded bg-[var(--bg-hover)] px-1.5 py-0.5 font-mono text-[10px] text-slate-800 dark:text-slate-200">
                    {g.result}
                  </span>
                  {g.time_control && <span>{g.time_control}</span>}
                  <span>{Math.ceil(g.total_plies / 2)} moves</span>
                  <span>{formatShortDate(g.created_at)}</span>
                </div>
                {g.opening_name && (
                  <div className="mt-1 truncate text-[11px] text-slate-600 dark:text-slate-400">
                    {g.opening_eco ? `${g.opening_eco} · ` : ""}
                    {g.opening_name}
                  </div>
                )}
              </div>
              <button
                type="button"
                disabled={isAnalyzing}
                onClick={() => onImportAndAnalyzeRemote(g, username.trim())}
                className="mt-2 inline-flex w-full items-center justify-center gap-1.5 rounded-md border border-emerald-400 bg-emerald-100 px-2.5 py-1.5 text-[11px] font-semibold text-emerald-900 transition hover:bg-emerald-200 disabled:opacity-50 dark:border-emerald-500/40 dark:bg-emerald-500/20 dark:text-emerald-300 dark:hover:bg-emerald-500/30"
              >
                <Play className="h-3 w-3" />
                Import &amp; {ANALYZE_ACTION_LABEL}
              </button>
            </div>
          ))
        )}
      </div>
    </div>
  );


  return (
    <>
      <div hidden={showPanel} className="shrink-0 border-b border-line bg-surface px-2 py-1 lg:border-r lg:border-b-0 lg:p-1">
        <button
          ref={triggerRef}
          type="button"
          onClick={() => {
            focusOnOpen.current = true;
            onToggleOpen();
          }}
          aria-label={isOverlay ? "Open navigation sidebar" : "Expand sidebar"}
          title={isOverlay ? "Open navigation sidebar" : "Expand sidebar"}
          aria-controls={GAMES_LIBRARY_ID}
          aria-expanded={showPanel}
          aria-haspopup={isOverlay ? "dialog" : undefined}
          className="inline-flex min-h-9 items-center justify-center gap-2 whitespace-nowrap rounded-lg border border-indigo-400 bg-indigo-100 px-3 text-xs font-bold text-indigo-900 shadow-xs transition hover:border-indigo-500 hover:bg-indigo-200 active:translate-y-px dark:border-indigo-400/60 dark:bg-indigo-500/20 dark:text-indigo-300 dark:hover:border-indigo-400/80 dark:hover:bg-indigo-500/30"
        >
          <PanelLeftOpen size={18} aria-hidden="true" />
          <span>Games Library</span>
        </button>
      </div>
      <dialog
        id={GAMES_LIBRARY_ID}
        ref={panelRef}
        aria-modal={showPanel && isOverlay ? true : undefined}
        aria-labelledby="games-library-heading"
        onCancel={(event) => {
          event.preventDefault();
          onCloseMobile();
        }}
        onClick={(event) => {
          if (!isOverlay || event.target !== event.currentTarget) return;
          const { left, right, top, bottom } = event.currentTarget.getBoundingClientRect();
          if (event.clientX < left || event.clientX >= right || event.clientY < top || event.clientY >= bottom) {
            onCloseMobile();
          }
        }}
        onKeyDown={(event) => {
          if (!isOverlay) return;
          if (["Escape", "ArrowLeft", "ArrowRight", "Home", "End", "f", "F"].includes(event.key)) {
            event.stopPropagation();
          }
          if (event.key !== "Tab") return;
          const controls = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(
            "button:enabled, a[href], input:enabled, select:enabled, textarea:enabled",
          )).filter((element) => element.getClientRects().length > 0);
          const first = controls[0];
          const last = controls.at(-1);
          if (event.shiftKey ? document.activeElement === first : document.activeElement === last) {
            event.preventDefault();
            (event.shiftKey ? last : first)?.focus();
          }
        }}
        className="fixed inset-x-auto top-12 bottom-0 left-0 m-0 h-[calc(100dvh-3rem)] max-h-none w-[min(320px,88vw)] max-w-none shrink-0 flex-col overflow-hidden border-r border-line bg-surface text-ink shadow-2xl backdrop:bg-slate-950/60 open:flex xl:static xl:h-auto xl:w-[296px] xl:shadow-none"
      >
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          {/* Library Header */}
          <div className="flex shrink-0 items-center gap-1 border-b border-line px-2 py-1">
            <button
              ref={collapseRef}
              type="button"
              onClick={onToggleOpen}
              aria-label="Collapse sidebar"
              title="Collapse sidebar"
              className="inline-flex size-10 shrink-0 items-center justify-center rounded-lg hover:bg-interactive"
            >
              <PanelLeftClose size={18} aria-hidden="true" />
            </button>
            <h2 id="games-library-heading" className="min-w-0 flex-1 text-xs font-bold">
              Games Library
            </h2>
            {activeLibraryTab === "my_games" && (
              <button
                type="button"
                onClick={() => void handleRefreshClick()}
                disabled={localLoading || refreshingLinked}
                className="inline-flex h-8 items-center gap-1 rounded-md border border-line-strong bg-elevated px-2 text-xs font-medium text-ink-secondary transition hover:border-ink-muted hover:bg-interactive hover:text-ink disabled:opacity-50"
                title="Pull new games from linked Chess.com/Lichess accounts and refresh list"
                aria-label="Refresh games"
              >
                <RefreshCw
                  className={`h-3 w-3 ${localLoading || refreshingLinked ? "animate-spin" : ""}`}
                />
                <span>Refresh</span>
              </button>
            )}
            {isOverlay && (
              <button
                type="button"
                onClick={onCloseMobile}
                aria-label="Close sidebar"
                className="inline-flex size-10 shrink-0 items-center justify-center rounded-lg hover:bg-interactive"
              >
                <X size={16} aria-hidden="true" />
              </button>
            )}
          </div>

          {/* 4 Library Tabs */}
          <div className="grid shrink-0 grid-cols-4 gap-0.5 border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-1">
            {DRAWER_TABS.map((tab) => {
              const Icon = tab.icon;
              const active = activeLibraryTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  aria-pressed={active}
                  onClick={() => {
                    setActiveLibraryTab(tab.id);
                    onClearError();
                  }}
                  className={`flex min-h-11 flex-col items-center justify-center gap-0.5 rounded-md border px-0.5 text-[11px] font-medium transition ${
                    active
                      ? "border-line-strong bg-surface text-ink shadow-xs"
                      : "border-transparent text-ink-secondary hover:bg-interactive hover:text-ink"
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  <span className="max-w-full truncate">{tab.label}</span>
                </button>
              );
            })}
          </div>

          {/* Live SSE Analysis Progress Bar */}
          {analysisJob && (
            <div className="shrink-0 border-b border-sky-400 bg-sky-100 px-3 py-2.5 dark:border-sky-500/30 dark:bg-sky-500/10">
              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-1.5">
                  <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-sky-800 dark:text-sky-400" />
                  <span className="truncate text-[11px] font-semibold text-sky-900 dark:text-sky-300">
                    {formatAnalysisPhase(analysisJob.phase)}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={onCancelAnalysis}
                  className="inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium text-rose-800 transition hover:bg-rose-200 dark:text-rose-300 dark:hover:bg-rose-500/20"
                  title="Hide progress. Analysis continues on the server."
                >
                  <X className="h-3 w-3" />
                  Hide progress
                </button>
              </div>
              <div className="mt-1 truncate text-[11px] text-slate-700 dark:text-slate-400">
                {analysisJob.gameLabel}
              </div>
              <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-slate-300 dark:bg-slate-800/80">
                <div
                  className="h-full rounded-full bg-gradient-to-r from-sky-600 to-emerald-500 transition-all duration-200"
                  style={{
                    width: `${Math.max(0, Math.min(100, analysisJob.percent))}%`,
                  }}
                />
              </div>
              <div className="mt-1 flex items-center justify-between text-[10px] tabular-nums text-slate-700 dark:text-slate-400">
                <span>
                  {analysisJob.total > 0
                    ? `${analysisJob.completed} / ${analysisJob.total}`
                    : "Starting..."}
                </span>
                <span className="font-semibold text-sky-900 dark:text-sky-300">
                  {analysisJob.percent.toFixed(0)}%
                </span>
              </div>
            </div>
          )}

          {/* Drawer Error Banner */}
          {drawerError && (
            <div className="flex shrink-0 items-start justify-between gap-2 border-b border-rose-400 bg-rose-100 px-3 py-2 text-[11px] text-rose-900 dark:border-rose-500/35 dark:bg-rose-500/15 dark:text-rose-300">
              <span className="break-words">{drawerError}</span>
              <button
                type="button"
                onClick={onClearError}
                className="shrink-0 rounded p-0.5 hover:bg-rose-200 dark:hover:bg-rose-500/20"
                aria-label="Dismiss error"
              >
                <X className="h-3 w-3" />
              </button>
            </div>
          )}

          {/* Library Body */}
          <div className="min-h-0 flex-1 overflow-hidden">
            {activeLibraryTab === "my_games" && (
              <div className="h-full space-y-2 overflow-y-auto p-3">
                {localLoading && localGames.length === 0 ? (
                  <div className="flex items-center justify-center gap-2 py-8 text-xs text-slate-600 dark:text-slate-400">
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Loading saved games...
                  </div>
                ) : localGames.length === 0 ? (
                  <div className="space-y-3 rounded-lg border border-dashed border-[var(--border-subtle)] p-4 text-center text-xs text-slate-600 dark:text-slate-400">
                    <p className="font-semibold text-slate-900 dark:text-slate-100">
                      No recent games yet
                    </p>
                    <div className="space-y-2 text-[11px]">
                      <div>
                        <button
                          type="button"
                          onClick={onOpenSettingsLinkedAccounts}
                          className="inline-flex items-center gap-1 font-semibold text-sky-800 underline hover:text-sky-950 dark:text-sky-400 dark:hover:text-sky-300"
                        >
                          <Settings className="h-3 w-3" />
                          Settings → Linked Chess Accounts
                        </button>
                      </div>
                      <div>
                        <button
                          type="button"
                          onClick={onOpenPastePgnModal}
                          className="inline-flex items-center gap-1 font-semibold text-emerald-800 underline hover:text-emerald-950 dark:text-emerald-400 dark:hover:text-emerald-300"
                        >
                          <ClipboardPaste className="h-3 w-3" />
                          Paste a PGN
                        </button>
                      </div>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="flex items-center justify-between px-0.5 text-[11px]">
                      <button
                        type="button"
                        onClick={onOpenSettingsLinkedAccounts}
                        className="text-sky-800 underline hover:text-sky-950 dark:text-sky-400 dark:hover:text-sky-300"
                      >
                        Linked Accounts
                      </button>
                      <button
                        type="button"
                        onClick={onOpenPastePgnModal}
                        className="font-semibold text-emerald-800 underline hover:text-emerald-950 dark:text-emerald-400 dark:hover:text-emerald-300"
                      >
                        Paste a PGN
                      </button>
                    </div>

                    {localGames.map((g) => {
                      const selected = g.game_id === selectedGameId;
                      return (
                        <div
                          key={g.game_id}
                          className={`group relative rounded-lg border p-2.5 transition ${
                            selected
                              ? "border-sky-400 bg-sky-100/70 dark:border-sky-500/60 dark:bg-sky-500/10"
                              : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] hover:border-[var(--border-strong)] hover:bg-[var(--bg-hover)]"
                          }`}
                        >
                          <button
                            type="button"
                            className="absolute inset-0 cursor-pointer rounded-lg"
                            aria-label={`Open ${g.white} vs ${g.black}, ${formatShortDate(g.created_at)}`}
                            aria-current={selected ? "true" : undefined}
                            onClick={() => {
                              onSelectLocalGame(g.game_id);
                              if (isOverlay) onCloseMobile();
                            }}
                          />
                          <div className="flex items-start justify-between gap-2">
                            <div className="min-w-0 flex-1">
                              <div className="truncate text-xs font-semibold text-slate-900 dark:text-slate-100">
                                {g.white}{" "}
                                <span className="font-normal text-slate-600 dark:text-slate-400">
                                  vs
                                </span>{" "}
                                {g.black}
                              </div>
                              <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[10px] text-slate-600 dark:text-slate-400">
                                <span className="rounded bg-[var(--bg-panel)] px-1.5 py-0.5 font-mono text-slate-800 dark:text-slate-200">
                                  {g.result}
                                </span>
                                <span className="uppercase">{g.source}</span>
                                {g.user_color && (
                                  <span className="capitalize">
                                    You: {g.user_color}
                                  </span>
                                )}
                                <span>{formatShortDate(g.created_at)}</span>
                              </div>
                            </div>
                            {g.is_analyzed ? (
                              <span
                                className="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-emerald-100 px-1.5 py-0.5 text-[10px] font-medium text-emerald-900 dark:bg-emerald-500/15 dark:text-emerald-300"
                                title="Analyzed"
                              >
                                <CheckCircle2 className="h-2.5 w-2.5" />
                                Done
                              </span>
                            ) : (
                              <span className="shrink-0 rounded-full bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-500/15 dark:text-amber-300">
                                New
                              </span>
                            )}
                          </div>

                          {g.opening_name && (
                            <div className="mt-1 truncate text-[11px] text-slate-600 dark:text-slate-400">
                              {g.opening_eco ? `${g.opening_eco} · ` : ""}
                              {g.opening_name}
                            </div>
                          )}

                          {g.is_analyzed ? (
                            <div className="mt-2 flex items-center justify-between border-t border-[var(--border-subtle)] pt-1.5 text-[10px] tabular-nums">
                              <span className="text-slate-600 dark:text-slate-400">
                                W:{" "}
                                <strong className="text-slate-900 dark:text-slate-100">
                                  {formatAccuracy(g.white_accuracy)}%
                                </strong>
                              </span>
                              <span className="text-slate-600 dark:text-slate-400">
                                B:{" "}
                                <strong className="text-slate-900 dark:text-slate-100">
                                  {formatAccuracy(g.black_accuracy)}%
                                </strong>
                              </span>
                              <span className="font-medium text-sky-800 dark:text-sky-400">
                                {g.critical_moments_count} key
                              </span>
                            </div>
                          ) : (
                            <button
                              type="button"
                              disabled={isAnalyzing}
                              onClick={() => {
                                onAnalyzeExistingGame(
                                  g.game_id,
                                  `${g.white} vs ${g.black}`,
                                );
                              }}
                              className="relative mt-2 inline-flex w-full items-center justify-center gap-1 rounded-md border border-emerald-400 bg-emerald-100 px-2 py-1 text-[11px] font-semibold text-emerald-900 hover:bg-emerald-200 disabled:opacity-50 dark:border-emerald-500/40 dark:bg-emerald-500/20 dark:text-emerald-300 dark:hover:bg-emerald-500/30"
                            >
                              <Play className="h-3 w-3" />
                              {ANALYZE_ACTION_LABEL} Game
                            </button>
                          )}
                        </div>
                      );
                    })}
                    {onLoadMore && (
                      <button type="button" disabled={localLoading} onClick={() => void onLoadMore()}
                        className="w-full rounded-lg border border-[var(--border-strong)] p-2 text-xs font-semibold hover:bg-[var(--bg-hover)]">
                        {localLoading ? "Loading…" : "Load more games"}
                      </button>
                    )}
                  </>
                )}
              </div>
            )}

            {activeLibraryTab === "chesscom" &&
              renderRemoteList(
                "chesscom",
                chesscomUser,
                setChesscomDraft,
                chesscomGames,
                chesscomLoading,
                chesscomFetchedOnce,
                "Chess.com username",
              )}

            {activeLibraryTab === "lichess" &&
              renderRemoteList(
                "lichess",
                lichessUser,
                setLichessDraft,
                lichessGames,
                lichessLoading,
                lichessFetchedOnce,
                "Lichess username",
              )}

            {activeLibraryTab === "pgn" && (
              <div className="flex h-full flex-col gap-3 overflow-y-auto p-3">
                <div className="rounded-md border border-amber-300 bg-amber-50 px-2.5 py-1.5 text-[10px] text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300">
                  Ephemeral session: pasted PGNs analyze in memory and never
                  save to history, Stats, or Puzzles.
                </div>

                <div>
                  <label
                    htmlFor="pgn-textarea"
                    className="mb-1.5 block text-xs font-medium text-slate-700 dark:text-slate-300"
                  >
                    Paste a PGN
                  </label>
                  <textarea
                    id="pgn-textarea"
                    value={pgnText}
                    onChange={(e) => setPgnText(e.target.value)}
                    rows={8}
                    placeholder={`[Event "Live Chess"]\n[White "Player1"]\n[Black "Player2"]\n\n1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 ...`}
                    className="w-full resize-y rounded-lg border border-slate-500 bg-[var(--bg-elevated)] p-2.5 font-mono text-[11px] leading-relaxed text-slate-900 placeholder:text-slate-500 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:placeholder:text-slate-400 dark:focus-visible:ring-sky-400"
                  />
                </div>

                <div>
                  <span className="mb-1.5 block text-xs font-medium text-slate-700 dark:text-slate-300">
                    Your Color
                  </span>
                  <div className="grid grid-cols-3 gap-1.5">
                    {(
                      [
                        { value: "white", label: "White" },
                        { value: "black", label: "Black" },
                        { value: "auto", label: "Auto" },
                      ] as const
                    ).map((opt) => (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => setPgnColor(opt.value)}
                        className={`rounded-lg border px-2 py-1.5 text-xs font-medium transition ${
                          pgnColor === opt.value
                            ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300"
                            : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
                        }`}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="mt-auto space-y-2 pt-2">
                  <button
                    type="button"
                    disabled={pgnSubmitting || isAnalyzing || !pgnText.trim()}
                    onClick={() => void handlePgnSubmit(true)}
                    className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-blue-700 px-3 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-blue-800 disabled:opacity-50 dark:bg-blue-600 dark:hover:bg-blue-500"
                  >
                    {pgnSubmitting ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Play className="h-3.5 w-3.5" />
                    )}
                    Load &amp; {ANALYZE_ACTION_LABEL}
                  </button>
                  <button
                    type="button"
                    disabled={pgnSubmitting || !pgnText.trim()}
                    onClick={() => void handlePgnSubmit(false)}
                    className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-[var(--bg-hover)] disabled:opacity-50 dark:text-slate-200"
                  >
                    Load Only (No {ANALYZE_ACTION_LABEL})
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      </dialog>
    </>
  );
}

export function WorkspaceFooter({ onOpenLegalModal }: Pick<GamesDrawerProps, "onOpenLegalModal">) {
  return (
    <footer className="flex shrink-0 flex-wrap items-baseline justify-between gap-x-5 gap-y-0.5 border-t border-line bg-elevated px-3 py-1 text-xs text-ink-secondary sm:px-4">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 font-medium">
        <button
          type="button"
          onClick={() => onOpenLegalModal("privacy")}
          className="underline underline-offset-2 hover:text-ink"
        >
          Privacy Policy
        </button>
        <button
          type="button"
          onClick={() => onOpenLegalModal("terms")}
          className="underline underline-offset-2 hover:text-ink"
        >
          Terms of Service
        </button>
        <button
          type="button"
          onClick={() => onOpenLegalModal("licenses")}
          className="underline underline-offset-2 hover:text-ink"
        >
          Licenses
        </button>
        {SOURCE_CODE_URL && <a
          href={SOURCE_CODE_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="underline underline-offset-2 hover:text-ink"
        >
          Open-source components
        </a>}
      </div>
      <p className="min-w-0 leading-snug" title={NON_AFFILIATION_NOTICE}>
        {NON_AFFILIATION_NOTICE}
      </p>
    </footer>
  );
}
