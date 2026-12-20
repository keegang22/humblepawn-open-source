import { useCallback, useState, type SetStateAction } from "react";

export function preference(key: string): string | null {
  try {
    return window.localStorage.getItem(`chess4_${key}`);
  } catch {
    return null;
  }
}

export function savePreference(key: string, value: string): boolean {
  try {
    window.localStorage.setItem(`chess4_${key}`, value);
    return true;
  } catch {
    return false;
  }
}

// Only appearance and board controls belong here. Never persist game or account data.
export function useToggle(key: string, initial = true) {
  const [enabled, setEnabled] = useState(() => {
    const value = preference(key);
    return value === null ? initial : value === "1";
  });
  const toggle = useCallback((action: SetStateAction<boolean>) => {
    const next = typeof action === "function" ? action(enabled) : action;
    savePreference(key, next ? "1" : "0");
    setEnabled(next);
  }, [enabled, key]);
  return [enabled, toggle] as const;
}
