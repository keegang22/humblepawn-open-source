import { Fragment, lazy, Suspense, useEffect, useState } from "react";
import { Heart } from "lucide-react";
import { PrimaryNavigation, WorkspaceFooter } from "./components/GamesDrawer";
import { Navbar } from "./components/Navbar";
import { APP_NAME, GUIDE_PATH, HOME_DESCRIPTION, HOME_HEADING, PGN_PATH, PUZZLES_PATH } from "./config/brand";
import type { AuthUser } from "./types/api";
import { AnalysisWorkspace } from "./analysis/AnalysisWorkspace";
import { Navigation } from "./workspace/Navigation";
import { WorkspaceDialogs } from "./workspace/WorkspaceDialogs";
import { useAccount } from "./workspace/useAccount";
import { useGameAnalysis } from "./workspace/useGameAnalysis";
import { useIdentity, type Identity } from "./workspace/useIdentity";
import { useLibrary } from "./workspace/useLibrary";
import { useWorkspace } from "./workspace/useWorkspace";

const LeakDashboard = lazy(() => import("./components/LeakDashboard").then((module) => ({ default: module.LeakDashboard })));
const DrillQueue = lazy(() => import("./components/DrillQueue").then((module) => ({ default: module.DrillQueue })));
const SparringBoard = lazy(() => import("./components/SparringBoard").then((module) => ({ default: module.SparringBoard })));

function Opening({ problem, retry }: { problem?: string | null; retry?: () => void }) {
  return (
    <div className="flex min-h-48 flex-1 flex-col items-center justify-center gap-3 p-6" role="status">
      <span className="text-sm text-[var(--text-secondary)]">{problem ?? "Loading your workspace…"}</span>
      {problem && retry && <button type="button" className="font-semibold underline" onClick={retry}>Try again</button>}
    </div>
  );
}

export default function App() {
  const identity = useIdentity();
  if (identity.authUser === undefined) return (
    <main className="mx-auto max-w-xl px-6 py-[8vh] text-[var(--text-primary)]">
      <h1 className="text-2xl font-bold">{HOME_HEADING}</h1>
      <p className="my-4">{HOME_DESCRIPTION}</p>
      <a className="underline" href={GUIDE_PATH}>How to analyze your first game</a>
      <a className="mt-2 block underline" href={PGN_PATH}>Stockfish PGN analysis</a>
      <a className="mt-2 block underline" href={PUZZLES_PATH}>Chess puzzles from your games</a>
      <Opening problem={identity.error} retry={identity.retry} />
    </main>
  );
  return <Workspace key={identity.generation} identity={identity} authUser={identity.authUser} />;
}

function Workspace({ identity, authUser }: { identity: Identity; authUser: AuthUser | null }) {
  const controls = useWorkspace();
  const account = useAccount(authUser, controls);
  const library = useLibrary(account, controls.setStatusToast);
  const game = useGameAnalysis(library, controls, account);
  const { handleLogout, notice } = identity;
  const { activeTab, setActiveTab, isFullscreen, showSettings, handleOpenAuth, setSupportOpen,
    showWebkitBanner, setShowWebkitBanner, statusToast, setStatusToast, setLegalTab, setLegalOpen } = controls;
  const { wallet, serverWalletKeys, pricingCatalog, updateWallet, handleSaveServerKey, handleDeleteServerKey,
    settings, byokHeaders, refreshSettings, recordUsageSpend } = account;
  const { refreshLocalGames } = library;
  const { handleImportAndAnalyzePgn } = game;
  const [played, setPlayed] = useState(false);
  const [viewedStats, setViewedStats] = useState(false);

  useEffect(() => {
    if (activeTab === "play_ai") setPlayed(true);
    if (activeTab === "stats") setViewedStats(true);
  }, [activeTab]);

  useEffect(() => {
    if (notice) setStatusToast(notice);
  }, [notice, setStatusToast]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (!params.has("code") || !params.has("state")) return;
    void import("./db/cloudSync").then((cloud) => cloud.completeCloudOAuthCallbackIfPresent())
      .then((provider) => {
        if (provider) setStatusToast(`${provider === "dropbox" ? "Dropbox" : "Google Drive"} connected for browser backup.`);
      })
      .catch(() => setStatusToast("Could not finish cloud backup authorization."));
  }, [setStatusToast]);

  return (
    <div className={`flex h-dvh w-full flex-col bg-canvas text-ink ${isFullscreen ? "overflow-hidden" : "min-h-[32rem]"}`}>
      {!isFullscreen && (
        <header className="sticky top-0 z-30 grid h-12 shrink-0 grid-cols-[auto_1fr_auto] items-center gap-2 border-b border-line bg-surface px-2 sm:px-4 lg:grid-cols-[1fr_auto_1fr] lg:gap-3">
          <div className="flex items-center gap-1.5">
            <span className="brand-name whitespace-nowrap text-base font-extrabold tracking-tight sm:text-lg">{APP_NAME}</span>
            <button
              type="button"
              aria-label="Support the Project"
              title="Support the Project"
              onClick={() => setSupportOpen(true)}
              className="inline-flex size-7 shrink-0 items-center justify-center rounded-full bg-[#BE185D] text-white transition hover:bg-[#9D174D]"
            >
              <Heart className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </div>
          <PrimaryNavigation activeAppTab={activeTab} onSelectAppTab={setActiveTab} />
          <Navbar
            authUser={authUser}
            onOpenAuth={handleOpenAuth}
            onSelectStats={() => setActiveTab("stats")}
            onOpenSettings={() => showSettings()}
            onLogout={() => void handleLogout()}
            wallet={wallet}
            serverWalletKeys={serverWalletKeys}
            onUpdateWallet={updateWallet}
            onSaveServerKey={handleSaveServerKey}
            onDeleteServerKey={handleDeleteServerKey}
            pricingCatalog={pricingCatalog}
            onSpendUsage={recordUsageSpend}
          />
        </header>
      )}

      {!isFullscreen && showWebkitBanner && (
        <div
          role="region"
          aria-label="Safari storage notice"
          className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-amber-400/50 bg-amber-50 px-4 py-1.5 text-xs text-amber-950 dark:border-amber-500/30 dark:bg-amber-950/40 dark:text-amber-200"
        >
          <span>
            Safari may clear browser storage after 7 days without site visits.{" "}
            <strong>Add to Home Screen / Dock</strong> or enable Cloud/File Backup in Settings to keep your games.
          </span>
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => showSettings()}
              className="font-semibold underline hover:opacity-80"
            >
              Open Backup Settings
            </button>
            <button
              type="button"
              onClick={() => setShowWebkitBanner(false)}
              aria-label="Dismiss Safari storage notice"
              className="font-medium opacity-75 hover:opacity-100"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      {statusToast && (
        <div
          role="status"
          className="pointer-events-none fixed bottom-4 left-1/2 z-50 w-max max-w-[94vw] text-center -translate-x-1/2 rounded-full border border-emerald-400 bg-emerald-100 px-4 py-2 text-xs font-semibold text-emerald-900 shadow-xl backdrop-blur-xs dark:border-emerald-500/40 dark:bg-[var(--bg-elevated)] dark:text-emerald-300"
        >
          {statusToast}
        </div>
      )}

      {(identity.error || account.accountError) && (
        <div role="alert" className="shrink-0 bg-amber-100 px-4 py-2 text-sm text-amber-950 dark:bg-amber-950 dark:text-amber-200">
          {identity.error ?? account.accountError}{" "}
          <button type="button" className="underline" onClick={() => identity.error ? identity.retry() : void refreshSettings()}>Retry</button>
        </div>
      )}
      <main className="flex min-h-0 min-w-0 flex-1 overflow-hidden">
        <div className={activeTab === "analysis" ? "flex min-h-0 min-w-0 flex-1 flex-col lg:flex-row" : "hidden"}>
          <Navigation controls={controls} account={account} library={library} game={game} />
          <div className="flex min-h-0 min-w-0 flex-1">
            <AnalysisWorkspace key={game.activeGame?.game_id ?? "empty"} controls={controls} account={account} game={game} />
          </div>
        </div>
        <Suspense fallback={<Opening />}>
          {(viewedStats || activeTab === "stats") && (
          <LeakDashboard
            visible={activeTab === "stats"}
            isSignedIn={Boolean(authUser)}
            key={authUser?.user_id ?? "guest"}
            settings={settings}
            wallet={wallet}
            serverWalletKeys={authUser ? serverWalletKeys : null}
            byokHeaders={byokHeaders}
            onOpenSettings={() => showSettings(true)}
            onSpendUsage={recordUsageSpend}
            onBatchComplete={() => {
              void refreshSettings();
              void refreshLocalGames();
            }}
            onGoToPuzzles={() => setActiveTab("puzzles")}
            onOpenGame={id => void game.openGame(id)}
            onBackToAnalysis={() => setActiveTab("analysis")}
          />
          )}
          {activeTab === "puzzles" && (
            <Fragment key="puzzles">
              <DrillQueue
                key={authUser?.user_id ?? "guest"}
                onExplainComplete={() => {
                  void refreshSettings();
                }}
                onBackToAnalysis={() => setActiveTab("analysis")}
                byokHeaders={byokHeaders}
                onSpendUsage={recordUsageSpend}
              />
            </Fragment>
          )}
          {(played || activeTab === "play_ai") && (
            <div className={activeTab === "play_ai" ? "flex min-h-0 min-w-0 flex-1" : "hidden"}>
              <SparringBoard
                visible={activeTab === "play_ai"}
                wallet={wallet}
                serverWalletKeys={authUser ? serverWalletKeys : null}
                byokHeaders={byokHeaders}
                onSpendUsage={recordUsageSpend}
                defaultElo={settings?.user_elo ?? 1500}
                onAnalyzeFinishedGame={(pgn, userColor, match) =>
                  handleImportAndAnalyzePgn(pgn, userColor, true, match)
                }
              />
            </div>
          )}
        </Suspense>
      </main>
      {!isFullscreen && (
        <WorkspaceFooter onOpenLegalModal={(tab) => {
          setLegalTab(tab);
          setLegalOpen(true);
        }} />
      )}
      <WorkspaceDialogs identity={identity} account={account} controls={controls} game={game} />
    </div>
  );
}
