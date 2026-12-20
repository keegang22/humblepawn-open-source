/** Manages Stats filter state, abort-safe leaks fetches, remote archive cost previews, and streamed batch-import jobs. */
import { useEffect, useMemo, useRef, useState } from "react";
import type {
  UsageCostBreakdown,
  UserSettingsResponse,
  WalletKeysResponse,
  AnalysisMode,
  BatchImportCompleteEvent,
  BatchImportProgressEvent,
  LeaksAnalyticsResponse,
  PlatformScope,
  RangeAnchor,
  StatsEstimateResponse,
  TimeControlCategory,
} from "../types/api";
import type { ByokWalletState } from "../utils/byokWallet";
import { estimateStatsCost, fetchLeaksAnalytics, streamBatchImport } from "../api/client";
import { getActiveProviderSpend } from "../utils/byokWallet";
import { presetToRangeSpec, TIME_CONTROL_OPTIONS, type RangePresetKey } from "./filters";

export interface StatsProps {
  visible: boolean;
  settings: UserSettingsResponse | null;
  wallet: ByokWalletState;
  serverWalletKeys: WalletKeysResponse | null;
  byokHeaders: Record<string, string>;
  onOpenSettings: () => void;
  onBatchComplete: () => void;
  onSpendUsage: (usage?: UsageCostBreakdown | null) => void;
  onGoToPuzzles: () => void;
  onBackToAnalysis: () => void;
  onOpenGame: (gameId: string) => void;
}

export function useStats(props: StatsProps) {
  const { visible, settings, wallet, serverWalletKeys } = props;
  const [platformScope, setPlatformScope] = useState<PlatformScope>("combined");
  const [timeControls, setTimeControls] = useState<TimeControlCategory[]>(TIME_CONTROL_OPTIONS.map(t => t.id));
  const [rangePreset, setRangePreset] = useState<RangePresetKey>("all");
  const [customAnchor, setCustomAnchor] = useState<RangeAnchor>("most_recent");
  const [customStart, setCustomStart] = useState(1);
  const [customEnd, setCustomEnd] = useState(10);
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [analysisMode, setAnalysisMode] = useState<AnalysisMode>("local");
  const [chesscomDraft, setChesscomUser] = useState<string>();
  const [lichessDraft, setLichessUser] = useState<string>();
  const chesscomUser = chesscomDraft ?? settings?.chesscom_username ?? "";
  const lichessUser = lichessDraft ?? settings?.lichess_username ?? "";
  const [analytics, setAnalytics] = useState<LeaksAnalyticsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const refresh = () => setReload(old => old + 1);
  const filters = useMemo(() => ({
    platform_scope: platformScope, time_controls: timeControls,
    range_spec: {
      ...presetToRangeSpec(rangePreset, customAnchor, customStart, customEnd),
      from_date: fromDate || null, to_date: toDate || null,
    },
  }), [platformScope, timeControls, rangePreset, customAnchor, customStart, customEnd, fromDate, toDate]);
  const invalid = fromDate && toDate && fromDate > toDate ? "Choose an end date on or after the start date."
    : rangePreset === "custom" && (!Number.isSafeInteger(customStart) || !Number.isSafeInteger(customEnd)
      || customStart < 1 || customEnd < customStart) ? "Use whole numbers starting at 1, with the end at or after the start."
    : null;
  useEffect(() => {
    if (!visible || invalid) return;
    const controller = new AbortController();
    const { signal } = controller;
    setError(null);
    setLoading(true);
    void fetchLeaksAnalytics(filters, signal).then(value => {
      if (!signal.aborted) setAnalytics(value);
    }).catch(problem => {
      if (!signal.aborted) setError(problem instanceof Error ? problem.message : "Could not load stats.");
    }).finally(() => {
      if (!signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [filters, invalid, visible, reload]);

  const provider = wallet.activeProvider;
  const model = provider === "openai" ? wallet.openaiModel : wallet.geminiModel;
  const spend = getActiveProviderSpend(wallet, serverWalletKeys);
  const selection = useMemo(() => ({
    ...filters,
    chesscom_username: platformScope === "lichess" ? null : chesscomUser.trim() || null,
    lichess_username: platformScope === "chesscom" ? null : lichessUser.trim() || null,
    analysis_mode: analysisMode,
    provider: analysisMode === "ai" ? provider : null,
    model_id: analysisMode === "ai" ? model : null,
  }), [filters, chesscomUser, lichessUser, platformScope, analysisMode, provider, model]);
  const hasUsername = Boolean(selection.chesscom_username || selection.lichess_username);
  const [estimate, setEstimate] = useState<StatsEstimateResponse | null>(null);
  const [estimating, setEstimating] = useState(false);
  const [batchRunning, setBatchRunning] = useState(false);
  const [progress, setProgress] = useState<BatchImportProgressEvent | null>(null);
  const [result, setResult] = useState<BatchImportCompleteEvent | null>(null);
  const [batchError, setBatchError] = useState<string | null>(null);
  const preview = useRef<AbortController | null>(null);
  const batch = useRef<AbortController | null>(null);
  useEffect(() => {
    // Drop stale archive counts whenever filters, usernames, or AI model change.
    setEstimate(null);
    setEstimating(false);
    setResult(null);
    setBatchError(null);
    return () => preview.current?.abort();
  }, [selection]);
  useEffect(() => () => batch.current?.abort(), []);

  async function previewArchive() {
    if (invalid || !hasUsername || batchRunning) return;
    preview.current?.abort();
    const controller = new AbortController();
    preview.current = controller;
    setEstimating(true);
    setBatchError(null);
    setResult(null);
    setEstimate(null);
    try {
      const summary = await estimateStatsCost({ ...selection, refresh_remote: true }, controller.signal);
      if (!controller.signal.aborted) setEstimate(summary);
    } catch (problem) {
      if (!controller.signal.aborted) {
        setBatchError(problem instanceof Error ? problem.message : "Unable to count the matching games.");
      }
    } finally {
      if (!controller.signal.aborted) setEstimating(false);
    }
  }

  const atCap = spend.capUsd !== null && spend.spentUsd >= spend.capUsd;
  const canStart = !invalid && !estimating && !batchRunning && hasUsername && !!estimate?.matching_games
    && (analysisMode === "local" || (spend.connected && !atCap));
  async function runBatch() {
    if (!canStart || !estimate || batch.current) return;
    const controller = new AbortController();
    batch.current = controller;
    setBatchRunning(true);
    setBatchError(null);
    setResult(null);
    setProgress(null);
    try {
      const done = await streamBatchImport({ ...selection, limit: estimate.matching_games }, {
        signal: controller.signal,
        byokHeaders: analysisMode === "ai" ? props.byokHeaders : undefined,
        onProgress: setProgress,
        // Count session spend only for fresh LLM calls; cached explanations are free.
        onMoment: event => { if (!event.cached) props.onSpendUsage(event.usage); },
      });
      if (!controller.signal.aborted) setResult(done);
    } catch (problem) {
      if (!controller.signal.aborted) {
        setBatchError(problem instanceof Error ? problem.message : "The analysis stream was interrupted.");
      }
    } finally {
      batch.current = null;
      if (!controller.signal.aborted) {
        setBatchRunning(false);
        setEstimate(null);
        refresh();
        props.onBatchComplete();
      }
    }
  }

  function toggleTimeControl(value: TimeControlCategory) {
    setTimeControls(items => items.includes(value)
      ? (items.length === 1 ? items : items.filter(item => item !== value))
      : [...items, value]);
  }

  return {
    platformScope, setPlatformScope, timeControls, toggleTimeControl, rangePreset, setRangePreset,
    customAnchor, setCustomAnchor, customStart, setCustomStart, customEnd, setCustomEnd,
    fromDate, setFromDate, toDate, setToDate, analysisMode, setAnalysisMode, chesscomUser,
    setChesscomUser, lichessUser, setLichessUser, analytics, loading, error, invalid, refresh,
    provider, model, spend, atCap, hasUsername, estimate, estimating, batchRunning, progress,
    result, batchError, previewArchive, canStart, runBatch,
  };
}

export type Stats = ReturnType<typeof useStats>;
