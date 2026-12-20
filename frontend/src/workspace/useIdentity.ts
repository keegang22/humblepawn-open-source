import { useEffect, useState } from "react";
import { fetchAuthMe, logoutAccount } from "../api/client";
import type { AuthModalMode } from "../components/AuthModal";
import type { AuthUser } from "../types/api";
import { loadWalletState, saveWalletState } from "../utils/byokWallet";

export function useIdentity() {
  const [authUser, setAuthUser] = useState<AuthUser | null>();
  const [error, setError] = useState<string | null>(null);
  const [generation, setGeneration] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void fetchAuthMe(controller.signal).then((session) => {
      if (!controller.signal.aborted) {
        setAuthUser(session.user);
        setError(null);
      }
    }).catch((problem) => {
      if (!controller.signal.aborted) {
        setError(problem instanceof Error ? problem.message : "Could not load this session.");
      }
    });
    return () => controller.abort();
  }, [attempt]);

  const changeOwner = (user: AuthUser | null, message: string) => {
    const wallet = loadWalletState();
    saveWalletState({
      ...wallet, geminiKey: "", openaiKey: "", geminiSpentUsd: 0, openaiSpentUsd: 0,
      geminiBudgetCapUsd: "", openaiBudgetCapUsd: "",
    });
    setAuthUser(user);
    setNotice(message);
    setGeneration((value) => value + 1);
    setError(null);
  };

  function handleAuthenticated(user: AuthUser, mode: AuthModalMode) {
    changeOwner(user, mode === "register" ? `Welcome, ${user.username}!` : `Signed in as ${user.username}.`);
  }

  async function handleLogout() {
    try {
      await logoutAccount();
      changeOwner(null, authUser ? "Signed out." : "Guest session cleared.");
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "Could not sign out. Please try again.");
    }
  }

  return {
    authUser, error, generation, notice, handleAuthenticated, handleLogout,
    handleProfileUpdated: setAuthUser,
    retry: () => { setError(null); setAttempt((value) => value + 1); },
    handleAccountDeleted: () => changeOwner(null, "Your account was deleted."),
  };
}

export type Identity = ReturnType<typeof useIdentity>;
