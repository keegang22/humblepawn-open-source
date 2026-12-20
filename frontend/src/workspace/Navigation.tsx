import { GamesDrawer } from "../components/GamesDrawer";
import type { Account } from "./useAccount";
import type { GameAnalysis } from "./useGameAnalysis";
import type { Library } from "./useLibrary";
import type { WorkspaceControls } from "./useWorkspace";

export function Navigation({ account, controls, game, library }: {
  account: Account;
  controls: WorkspaceControls;
  game: GameAnalysis;
  library: Library;
}) {
  const { drawerOpen, setDrawerOpen, activeTab, setActiveTab, showSettings, setPastePgnOpen,
    setLegalTab, setLegalOpen } = controls;
  const { settings } = account;
  const {
    activeGame, openGame, runAnalysisStream, handleImportAndAnalyzeRemote,
    handleImportAndAnalyzePgn, analysisJob, handleCancelAnalysis,
  } = game;
  const {
    localGames, localLoading, handleRefreshGames, handleFetchRemote, drawerError, setDrawerError,
  } = library;
  return (
    <GamesDrawer
      open={drawerOpen}
      onToggleOpen={() => setDrawerOpen((prev) => !prev)}
      onCloseMobile={() => setDrawerOpen(false)}
      activeAppTab={activeTab}
      onSelectAppTab={setActiveTab}
      onOpenSettingsLinkedAccounts={() => showSettings(true)}
      onOpenPastePgnModal={() => setPastePgnOpen(true)}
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
  );
}
