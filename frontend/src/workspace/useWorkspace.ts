/** Ephemeral UI shell state (tab, dialogs, fullscreen, toast, responsive drawer) plus persisted theme/sidebar/storage toggles. */
import { useCallback, useEffect, useState } from "react";
import type { AuthModalMode } from "../components/AuthModal";
import type { LegalModalTab } from "../components/LegalModal";
import type { AppTab } from "../components/Navbar";
import type { ThemePreference } from "../components/SettingsModal";
import { isNonStandaloneWebKit } from "../db/storageHealth";
import {
  HOME_TITLE,
  APP_NAME,
  PLAY_AI_NAV_LABEL,
  PUZZLES_NAV_LABEL,
  STATS_NAV_LABEL,
} from "../config/brand";
import { preference, savePreference, useToggle } from "./preferences";

function tabTitleFor(tab: AppTab): string {
  switch (tab) {
    case "analysis":
      return HOME_TITLE;
    case "play_ai":
      return `${PLAY_AI_NAV_LABEL} — ${APP_NAME}`;
    case "puzzles":
      return `${PUZZLES_NAV_LABEL} — ${APP_NAME}`;
    case "stats":
      return `${STATS_NAV_LABEL} — ${APP_NAME}`;
  }
}

export function useWorkspace() {
  const [theme, setTheme] = useState<ThemePreference>(() =>
    preference("theme") === "light" ? "light" : "dark",
  );
  const [activeTab, setActiveTab] = useState<AppTab>(() =>
    window.location.hash === "#puzzles" ? "puzzles" : "analysis",
  );
  const [desktop, setDesktop] = useState(() => window.innerWidth >= 1024);
  const [wideDrawer, setWideDrawer] = useToggle("sidebar");
  const [mobileDrawer, setMobileDrawer] = useState(false);
  // Keep persisted desktop collapse state separate from the transient mobile overlay.
  const drawerOpen = desktop ? wideDrawer : mobileDrawer;
  const setDrawerOpen = desktop ? setWideDrawer : setMobileDrawer;
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [authModalMode, setAuthModalMode] = useState<AuthModalMode>("login");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [focusLinkedAccounts, setFocusLinkedAccounts] = useState(false);
  const [supportOpen, setSupportOpen] = useState(false);
  const [pastePgnOpen, setPastePgnOpen] = useState(() => window.location.hash === "#paste-pgn");
  useEffect(() => {
    if (["#paste-pgn", "#puzzles"].includes(window.location.hash)) {
      window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
    }
  }, []);
  const [legalOpen, setLegalOpen] = useState(false);
  const [legalTab, setLegalTab] = useState<LegalModalTab>("privacy");
  const [statusToast, setStatusToast] = useState<string | null>(null);
  const [showWebkitBanner, setShowWebkitBanner] = useToggle(
    "show_storage_notice", isNonStandaloneWebKit(),
  );

  useEffect(() => {
    const media = window.matchMedia("(min-width: 1024px)");
    function resize() {
      setDesktop(media.matches);
      setMobileDrawer(false);
    }
    media.addEventListener("change", resize);
    return () => media.removeEventListener("change", resize);
  }, []);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
  }, [theme]);

  // Sync dynamic document.title with active tab
  useEffect(() => {
    document.title = tabTitleFor(activeTab);
  }, [activeTab]);
  // Ephemeral status toast auto-clear
  useEffect(() => {
    if (!statusToast) return;
    const timer = window.setTimeout(() => setStatusToast(null), 4500);
    return () => window.clearTimeout(timer);
  }, [statusToast]);
  const handleOpenAuth = useCallback((mode: AuthModalMode) => {
    setAuthModalMode(mode);
    setAuthModalOpen(true);
  }, []);

  const navigate = useCallback((tab: AppTab) => {
    setActiveTab(tab);
    setMobileDrawer(false);
    setIsFullscreen(false);
  }, []);

  const showSettings = useCallback((linked = false) => {
    setFocusLinkedAccounts(linked);
    setSettingsOpen(true);
    setMobileDrawer(false);
  }, []);

  const applyTheme = useCallback((next: ThemePreference) => {
    setTheme(next);
    const saved = savePreference("theme", next);
    setStatusToast(saved ? "Settings saved." : "Settings saved. This browser could not save the theme.");
  }, []);

  return {
    theme, applyTheme, activeTab, setActiveTab: navigate, drawerOpen, setDrawerOpen,
    isFullscreen, setIsFullscreen, authModalOpen, setAuthModalOpen, authModalMode,
    handleOpenAuth, settingsOpen, setSettingsOpen, focusLinkedAccounts, showSettings,
    supportOpen, setSupportOpen, pastePgnOpen, setPastePgnOpen, legalOpen, setLegalOpen,
    legalTab, setLegalTab, statusToast, setStatusToast, showWebkitBanner, setShowWebkitBanner,
    dialogOpen: authModalOpen || settingsOpen || supportOpen || pastePgnOpen || legalOpen || mobileDrawer,
  };
}

export type WorkspaceControls = ReturnType<typeof useWorkspace>;
