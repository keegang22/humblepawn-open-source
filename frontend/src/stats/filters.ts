import type { RangeAnchor, RangeSpec, TimeControlCategory } from "../types/api";

export type RangePresetKey =
  | "all"
  | "last_3"
  | "last_10"
  | "last_20"
  | "last_50"
  | "first_5"
  | "first_20"
  | "custom";

export const TIME_CONTROL_OPTIONS: { id: TimeControlCategory; label: string }[] = [
  { id: "rapid", label: "Rapid" },
  { id: "blitz", label: "Blitz" },
  { id: "bullet", label: "Bullet" },
  { id: "classical", label: "Classical" },
];

export const RANGE_PRESET_OPTIONS: { key: RangePresetKey; label: string }[] = [
  { key: "all", label: "All games" },
  { key: "last_3", label: "Last 3" },
  { key: "last_10", label: "Last 10" },
  { key: "last_20", label: "Last 20" },
  { key: "last_50", label: "Last 50" },
  { key: "first_5", label: "First 5" },
  { key: "first_20", label: "First 20" },
  { key: "custom", label: "Custom range" },
];

export function presetToRangeSpec(
  preset: RangePresetKey,
  customAnchor: RangeAnchor,
  customStart: number,
  customEnd: number,
): RangeSpec {
  switch (preset) {
    case "all":
      return { mode: "all", anchor: "most_recent", start: 1, end: 20 };
    case "last_3":
      return { mode: "last_n", anchor: "most_recent", start: 1, end: 3 };
    case "last_10":
      return { mode: "last_n", anchor: "most_recent", start: 1, end: 10 };
    case "last_20":
      return { mode: "last_n", anchor: "most_recent", start: 1, end: 20 };
    case "last_50":
      return { mode: "last_n", anchor: "most_recent", start: 1, end: 50 };
    case "first_5":
      return { mode: "first_n", anchor: "first_played", start: 1, end: 5 };
    case "first_20":
      return { mode: "first_n", anchor: "first_played", start: 1, end: 20 };
    case "custom": {
      const safeStart = Math.max(1, Math.floor(customStart || 1));
      const safeEnd = Math.max(safeStart, Math.floor(customEnd || safeStart));
      return {
        mode: "custom",
        anchor: customAnchor,
        start: safeStart,
        end: safeEnd,
      };
    }
  }
}

export function formatCost(usd: number): string {
  return new Intl.NumberFormat("en-US", {
    style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 9,
  }).format(usd);
}
