import type { ArchiveSelection, ArchiveStatus } from "../types/api";

export function importCount(preset: string, custom: string) {
  if (preset === "all") return null;
  const text = preset === "custom" ? custom : preset;
  const value = Number(text);
  return /^\d+$/.test(text) && Number.isSafeInteger(value) && value > 0 ? value : 0;
}

export function matchedSelection(selection: ArchiveSelection, results: ArchiveStatus[]) {
  const ready = results.filter(item => !item.failed && (item.count ?? 0) > 0);
  const total = ready.reduce((sum, item) => sum + (item.count ?? 0), 0);
  return {
    selected: {
      ...selection,
      chesscom_username: ready.some(item => item.source === "chesscom") ? selection.chesscom_username : null,
      lichess_username: ready.some(item => item.source === "lichess") ? selection.lichess_username : null,
    },
    matches: Math.min(selection.count ?? Infinity, total),
  };
}
