import { useState, useSyncExternalStore } from "react";
import { GamesDrawer } from "../components/GamesDrawer";
import type { Account } from "./useAccount";
import type { GameAnalysis } from "./useGameAnalysis";
import type { Library } from "./useLibrary";
import type { WorkspaceControls } from "./useWorkspace";

const DESKTOP_DRAWER_QUERY = "(min-width: 1024px)";
const DOCKED_DRAWER_QUERY = "(min-width: 1280px)";

function getDrawerViewport() {
  if (window.matchMedia(DOCKED_DRAWER_QUERY).matches) return "docked";
  if (window.matchMedia(DESKTOP_DRAWER_QUERY).matches) return "middle";
  return "mobile";
}

function subscribeToDrawerViewport(listener: () => void) {
  const desktop = window.matchMedia(DESKTOP_DRAWER_QUERY);
  const docked = window.matchMedia(DOCKED_DRAWER_QUERY);
  desktop.addEventListener("change", listener);
  docked.addEventListener("change", listener);
  return () => {
    desktop.removeEventListener("change", listener);
    docked.removeEventListener("change", listener);
  };
}

export function Navigation({ account, controls, game, library }: {
  account: Account;
  controls: WorkspaceControls;
  game: GameAnalysis;
  library: Library;
}) {
  const { drawerOpen, setDrawerOpen, activeTab, setActiveTab, showSettings, setPastePgnOpen,
    setLegalTab, setLegalOpen } = controls;
  const viewport = useSyncExternalStore(subscribeToDrawerViewport, getDrawerViewport);
  const [middleDrawerOpen, setMiddleDrawerOpen] = useState(false);
  const showingAnalysis = activeTab === "analysis" && !controls.isFullscreen;
  const otherDialogOpen = controls.authModalOpen || controls.settingsOpen || controls.supportOpen
    || controls.pastePgnOpen || controls.legalOpen;
  const setOpen = viewport === "middle" ? setMiddleDrawerOpen : setDrawerOpen;
  const open = showingAnalysis && (
    viewport === "docked"
      ? drawerOpen
      : !otherDialogOpen && (viewport === "middle" ? middleDrawerOpen : drawerOpen)
  );

  if (middleDrawerOpen && (viewport !== "middle" || !showingAnalysis || otherDialogOpen)) {
    setMiddleDrawerOpen(false);
  }

  const { settings } = account;
  const {
    activeGame, openGame, runAnalysisStream, handleImportAndAnalyzeRemote,
    handleImportAndAnalyzePgn, analysisJob, handleCancelAnalysis,
  } = game;
  const {
    localGames, localLoading, handleRefreshGames, handleFetchRemote, drawerError, setDrawerError,
  } = library;
  return (
    <div hidden={!showingAnalysis} className="contents">
      <GamesDrawer
        open={open}
        onToggleOpen={() => setOpen((prev) => !prev)}
        onCloseMobile={() => {
          if (viewport !== "docked") setOpen(false);
        }}
        activeAppTab={activeTab}
        onSelectAppTab={setActiveTab}
        onOpenSettingsLinkedAccounts={() => showSettings(true)}
        onOpenPastePgnModal={() => {
          if (viewport !== "docked") setOpen(false);
          setPastePgnOpen(true);
        }}
        onOpenLegalModal={(tab) => {
          setLegalTab(tab);
          setLegalOpen(true);
        }}
        localGames={localGames}
        localLoading={localLoading}
        selectedGameId={activeGame?.game_id ?? null}
        onRefreshGames={() => handleRefreshGames()}
        onLoadMore={library.loadMore}
        onSelectLocalGame={(id) => void openGame(id, true)}
        onAnalyzeExistingGame={(id, label) =>
          void runAnalysisStream(id, label, false)
        }
        chesscomDefaultUsername={settings?.chesscom_username ?? ""}
        lichessDefaultUsername={settings?.lichess_username ?? ""}
        onFetchRemote={handleFetchRemote}
        onImportAndAnalyzeRemote={(g, user) =>
          void handleImportAndAnalyzeRemote(g, user)
        }
        onImportAndAnalyzePgn={(pgn, color, analyze) =>
          handleImportAndAnalyzePgn(pgn, color, analyze, true)
        }
        analysisJob={analysisJob}
        onCancelAnalysis={handleCancelAnalysis}
        drawerError={drawerError}
        onClearError={() => setDrawerError(null)}
      />
    </div>
  );
}
