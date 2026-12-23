/** Manages Stats filter state, abort-safe leaks fetches, remote archive cost previews, and streamed batch-import jobs. */
import { useEffect, useMemo, useRef, useState } from "react";
import type {
  ArchiveJob, ArchiveStatus, ArchiveCounts, ArchiveSelection,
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
import { importCount, matchedSelection } from "./importSelection";
import { pauseArchiveJob, currentArchiveJob, cancelArchiveJob, streamArchive, estimateStatsCost, fetchLeaksAnalytics, streamBatchImport } from "../api/client";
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
  const [preferredMode, setAnalysisMode] = useState<AnalysisMode>("local");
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
  const [scope, setScope] = useState<PlatformScope>("combined");
  const [preset, setPreset] = useState("25");
  const [custom, setCustom] = useState("");
  const count = importCount(preset, custom);
  const bulk = count === null || count > 200;
  const analysisMode = bulk ? "local" : preferredMode;
  const selection = useMemo<ArchiveSelection>(() => ({
    count, time_controls: timeControls, from_date: fromDate || null, to_date: toDate || null,
    chesscom_username: scope === "lichess" ? null : chesscomUser.trim() || null,
    lichess_username: scope === "chesscom" ? null : lichessUser.trim() || null,
  }), [scope, count, timeControls, fromDate, toDate, chesscomUser, lichessUser]);
  const [ready, setReady] = useState<ArchiveSelection | null>(null);
  const [statuses, setStatuses] = useState<ArchiveStatus[]>([]);
  const [job, setJob] = useState<ArchiveJob | null>(null);
  const [counts, setCounts] = useState<ArchiveCounts | null>(null);
  const updateStatus = (item: ArchiveStatus) =>
    setStatuses(old => [...old.filter(entry => entry.source !== item.source), item]);
  const requestFor = (target: ArchiveSelection, limit: number) => ({
    platform_scope: (target.chesscom_username && target.lichess_username ? "combined"
      : target.lichess_username ? "lichess" : "chesscom") as PlatformScope,
    chesscom_username: target.chesscom_username, lichess_username: target.lichess_username,
    time_controls: target.time_controls,
    range_spec: { mode: "last_n" as const, anchor: "most_recent" as const, start: 1, end: limit,
      from_date: target.from_date, to_date: target.to_date },
    analysis_mode: analysisMode, provider: analysisMode === "ai" ? provider : null,
    model_id: analysisMode === "ai" ? model : null,
  });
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
    setStatuses([]);
    setCounts(null);
    setReady(null);
    setEstimate(null);
    setEstimating(false);
    setResult(null);
    setBatchError(null);
    return () => preview.current?.abort();
  }, [selection, analysisMode, provider, model]);
  useEffect(() => {
    if (!visible || batchRunning) return;
    const controller = new AbortController();
    const load = () => currentArchiveJob(controller.signal).then(value => {
      if (!controller.signal.aborted) setJob(value);
    }).catch(() => {
      if (!controller.signal.aborted) setBatchError("Unable to check saved imports.");
    });
    void load();
    const timer = job?.running ? window.setInterval(load, 2500) : undefined;
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [visible, batchRunning, job?.running]);
  useEffect(() => () => batch.current?.abort(), []);

  async function previewArchive() {
    if (job || invalid || !hasUsername || batchRunning || count === 0) return;
    setStatuses([]);
    setCounts(null);
    setReady(null);
    preview.current?.abort();
    const controller = new AbortController();
    preview.current = controller;
    setEstimating(true);
    setBatchError(null);
    setResult(null);
    setEstimate(null);
    try {
      const results: ArchiveStatus[] = [];
      await streamArchive(selection, controller.signal, status => {
        updateStatus(status);
        if (status.count !== undefined) results.push(status);
      });
      const { selected, matches } = matchedSelection(selection, results);
      if (!matches || controller.signal.aborted) return;
      setReady(selected);
      if (bulk) return;
      const summary = await estimateStatsCost({ ...requestFor(selected, matches),
        refresh_remote: false, known_game_count: matches }, controller.signal);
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
  const canStart = !invalid && !estimating && !batchRunning && !job && !!ready && (bulk || !!estimate?.matching_games)
    && (analysisMode === "local" || (spend.connected && !atCap));
  function cancelPreview() {
    preview.current?.abort();
    setStatuses([]);
    setEstimating(false);
    setReady(null);
  }

  async function pause() {
    if (!job) return;
    try {
      await pauseArchiveJob(job.id);
      batch.current?.abort();
    } catch {
      setBatchError("Could not pause this import. Please retry.");
    }
  }

  async function cancelJob() {
    if (!job) return;
    batch.current?.abort();
    try {
      await cancelArchiveJob(job.id);
      setJob(null);
      setCounts(null);
      setStatuses([]);
      setBatchError(null);
    } catch {
      setBatchError("Could not cancel the saved import. Please retry.");
    }
  }

  async function runBatch(resume?: ArchiveJob) {
    const target = resume?.selection ?? ready;
    if (!target || (!resume && !canStart) || batch.current) return;
    const local = !!resume || analysisMode === "local";
    if (!local && (!estimate || !window.confirm("Authorize paid coaching for up to " +
      estimate.matching_games + " games? Estimated cost $" + estimate.min_cost_usd.toFixed(4) +
      "–$" + estimate.max_cost_usd.toFixed(4) + ". Actual charges may vary."))) return;
    const controller = new AbortController();
    batch.current = controller;
    setBatchRunning(true);
    setBatchError(null);
    setResult(null);
    setProgress(null);
    try {
      if (local) {
        setStatuses([]);
        await streamArchive(target, controller.signal, updateStatus, {
          id: resume?.id, counts: setCounts,
          started: id => setJob({ id, selection: target, running: true,
            fetched: 0, skipped: 0, failed: 0, analyzed: 0 }),
        });
        setJob(null);
        setStatuses([]);
        return;
      }
      if (!estimate) return;
      const done = await streamBatchImport({ ...requestFor(target, estimate.matching_games), limit: estimate.matching_games }, {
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
      setReady(null);
      setBatchRunning(false);
      setEstimate(null);
      refresh();
      props.onBatchComplete();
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
    result, batchError, previewArchive, canStart, runBatch, scope, setScope, preset, setPreset,
    count, custom, setCustom, bulk, statuses, ready, job, counts, cancelJob, cancelPreview,
    pause,
  };
}

export type Stats = ReturnType<typeof useStats>;
