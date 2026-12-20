import { lazy, Suspense } from "react";
import type { Account } from "./useAccount";
import type { GameAnalysis } from "./useGameAnalysis";
import type { Identity } from "./useIdentity";
import type { WorkspaceControls } from "./useWorkspace";

const SettingsModal = lazy(() => import("../components/SettingsModal").then((module) => ({ default: module.SettingsModal })));
const AuthModal = lazy(() => import("../components/AuthModal").then((module) => ({ default: module.AuthModal })));
const LegalModal = lazy(() => import("../components/LegalModal").then((module) => ({ default: module.LegalModal })));
const SupportModal = lazy(() => import("../components/SupportModal").then((module) => ({ default: module.SupportModal })));
const PastePgnModal = lazy(() => import("../components/PastePgnModal").then((module) => ({ default: module.PastePgnModal })));

export function WorkspaceDialogs({ controls, identity, account, game }: {
  controls: WorkspaceControls;
  identity: Identity;
  account: Account;
  game: GameAnalysis;
}) {
  const {
    settingsOpen, setSettingsOpen, theme, focusLinkedAccounts, handleOpenAuth,
    authModalOpen, authModalMode, setAuthModalOpen, setLegalTab, setLegalOpen,
    supportOpen, setSupportOpen, setStatusToast, pastePgnOpen, setPastePgnOpen, legalOpen, legalTab,
  } = controls;
  const { authUser, settings, handleSaveSettings } = account;
  const { handleAuthenticated, handleAccountDeleted, handleProfileUpdated } = identity;
  const { handleImportAndAnalyzePgn, analysisJob } = game;
  return (
    <Suspense fallback={<div role="status" className="fixed inset-x-0 bottom-6 z-50 text-center">Opening…</div>}>
      {settingsOpen && <SettingsModal
        open={settingsOpen}
        authUser={authUser}
        settings={settings}
        currentTheme={theme}
        focusLinkedAccounts={focusLinkedAccounts}
        onClose={() => {
          setSettingsOpen(false);
        }}
        onSave={handleSaveSettings}
        onOpenAuth={handleOpenAuth}
        onProfileUpdated={handleProfileUpdated}
        onAccountDeleted={() => void handleAccountDeleted()}
      />}

      {authModalOpen && <AuthModal
        open={authModalOpen}
        initialMode={authModalMode}
        onClose={() => setAuthModalOpen(false)}
        onAuthenticated={(user, mode) => void handleAuthenticated(user, mode)}
        onOpenLegalModal={(tab) => {
          setLegalTab(tab);
          setLegalOpen(true);
        }}
      />}

      {supportOpen && <SupportModal
        open={supportOpen}
        onClose={() => setSupportOpen(false)}
        onCopiedEmail={() => setStatusToast("Email Copied")}
      />}

      {pastePgnOpen && <PastePgnModal
        open={pastePgnOpen}
        isAnalyzing={analysisJob !== null}
        onClose={() => setPastePgnOpen(false)}
        onSubmitPgn={(pgn, color, analyzeNow) =>
          handleImportAndAnalyzePgn(pgn, color, analyzeNow, true)
        }
      />}

      {legalOpen && <LegalModal
        open={legalOpen}
        activeTab={legalTab}
        onSelectTab={setLegalTab}
        onClose={() => setLegalOpen(false)}
      />}
    </Suspense>
  );
}
