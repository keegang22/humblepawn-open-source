/** Manages Stats filters, abort-safe leaks fetches, whole-archive imports, and analysis of saved games. */
import { useEffect, useMemo, useRef, useState } from "react";
import type {
  ArchiveJob, ArchiveStatus, ArchiveCounts, ArchiveSelection, ImportCounts, SavedGameCounts,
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
import { importCount } from "./importSelection";
import {
  pauseArchiveJob, currentArchiveJob, cancelArchiveJob, streamArchive, estimateStatsCost, fetchLeaksAnalytics,
  fetchSavedCounts, saveLichessGames, streamBatchImport,
} from "../api/client";
import { importLichessArchive } from "../api/lichess";
import { getActiveProviderSpend } from "../utils/byokWallet";
import { presetToRangeSpec, TIME_CONTROL_OPTIONS, type RangePresetKey } from "./filters";

export interface StatsProps {
  visible: boolean;
  isSignedIn: boolean;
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
  // Analysis reads saved games through the filter bar. It never contacts a chess platform.
  const selection = useMemo<ArchiveSelection>(() => ({
    task: "analyze", platform_scope: platformScope, count, time_controls: timeControls,
    from_date: fromDate || null, to_date: toDate || null, chesscom_username: null, lichess_username: null,
  }), [platformScope, count, timeControls, fromDate, toDate]);
  const importUsers = {
    chesscom: scope === "lichess" ? "" : chesscomUser.trim(),
    lichess: scope === "chesscom" ? "" : lichessUser.trim(),
  };
  const hasUsername = Boolean(importUsers.chesscom || importUsers.lichess);
  const [saved, setSaved] = useState<SavedGameCounts | null>(null);
  const [statuses, setStatuses] = useState<ArchiveStatus[]>([]);
  const [importing, setImporting] = useState(false);
  const [imported, setImported] = useState<Partial<Record<ArchiveStatus["source"], ImportCounts>>>({});
  const [importError, setImportError] = useState<string | null>(null);
  const [job, setJob] = useState<ArchiveJob | null>(null);
  const [counts, setCounts] = useState<ArchiveCounts | null>(null);
  const updateStatus = (item: ArchiveStatus) =>
    setStatuses(old => [...old.filter(entry => entry.source !== item.source), item]);
  const [estimate, setEstimate] = useState<StatsEstimateResponse | null>(null);
  const [batchRunning, setBatchRunning] = useState(false);
  const [progress, setProgress] = useState<BatchImportProgressEvent | null>(null);
  const [result, setResult] = useState<BatchImportCompleteEvent | null>(null);
  const [batchError, setBatchError] = useState<string | null>(null);
  const batch = useRef<AbortController | null>(null);
  // Local analysis takes the newest games without one. Coaching covers the newest games either way.
  const available = analysisMode === "ai" ? saved?.matching ?? 0 : saved?.unanalyzed ?? 0;
  const selected = Math.min(count ?? Infinity, available);
  const requestFor = (limit: number) => ({
    platform_scope: platformScope, time_controls: timeControls,
    range_spec: { mode: "last_n" as const, anchor: "most_recent" as const, start: 1, end: limit,
      from_date: selection.from_date, to_date: selection.to_date },
    analysis_mode: analysisMode, provider: analysisMode === "ai" ? provider : null,
    model_id: analysisMode === "ai" ? model : null,
  });
  useEffect(() => {
    setCounts(null);
    setResult(null);
    setBatchError(null);
  }, [selection, analysisMode, provider, model]);
  useEffect(() => {
    // Zero is an unfinished custom count. The saved totals do not depend on it.
    if (!visible || invalid || batchRunning || importing) return;
    const controller = new AbortController();
    const { signal } = controller;
    setSaved(null);
    void fetchSavedCounts({ ...selection, count: null }, signal).then(value => {
      if (!signal.aborted) setSaved(value);
    }).catch(problem => {
      if (!signal.aborted) setBatchError(problem instanceof Error ? problem.message : "Unable to count saved games.");
    });
    return () => controller.abort();
  }, [selection, visible, invalid, batchRunning, importing, reload]);
  useEffect(() => {
    setEstimate(null);
    if (!visible || analysisMode !== "ai" || !selected || batchRunning) return;
    const controller = new AbortController();
    const { signal } = controller;
    void estimateStatsCost({ ...requestFor(selected), refresh_remote: false, known_game_count: selected }, signal)
      .then(value => { if (!signal.aborted) setEstimate(value); })
      .catch(problem => {
        if (!signal.aborted) setBatchError(problem instanceof Error ? problem.message : "Unable to estimate the cost.");
      });
    return () => controller.abort();
  }, [visible, analysisMode, provider, model, selected, batchRunning, selection]);
  useEffect(() => {
    if (!visible || batchRunning || importing) return;
    const controller = new AbortController();
    const load = () => currentArchiveJob(controller.signal).then(value => {
      if (!controller.signal.aborted) setJob(value);
    }).catch(() => {
      if (!controller.signal.aborted) setBatchError("Unable to check for a paused job.");
    });
    void load();
    const timer = job?.running ? window.setInterval(load, 2500) : undefined;
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [visible, batchRunning, importing, job?.running]);
  useEffect(() => () => batch.current?.abort(), []);

  const atCap = spend.capUsd !== null && spend.spentUsd >= spend.capUsd;
  const busy = batchRunning || importing || !!job;
  const canImport = hasUsername && !busy;
  const canAnalyze = !invalid && !busy && selected > 0
    && (analysisMode === "local" || (!!estimate && spend.connected && !atCap));

  async function runImport() {
    if (!canImport || batch.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    batch.current = controller;
    setImporting(true);
    setImportError(null);
    setImported({});
    setStatuses([]);
    setCounts(null);
    setResult(null);
    const { chesscom, lichess } = importUsers;
    const tasks: Promise<unknown>[] = [];
    if (chesscom) {
      const target: ArchiveSelection = {
        task: "import", platform_scope: "chesscom", chesscom_username: chesscom, lichess_username: null,
        count: null, time_controls: TIME_CONTROL_OPTIONS.map(t => t.id), from_date: null, to_date: null,
      };
      tasks.push(streamArchive(target, signal, updateStatus, {
        started: id => setJob({ id, selection: target, running: true,
          fetched: 0, imported: 0, skipped: 0, failed: 0, analyzed: 0, total: 0 }),
        counts: value => setImported(old => ({ ...old, chesscom: value })),
      }).then(() => setJob(null)));
    }
    if (lichess) {
      tasks.push(importLichessArchive(lichess, {
        signal, save: rows => saveLichessGames(lichess, rows, signal),
        onCounts: value => setImported(old => ({ ...old, lichess: value })),
        onStatus: message => updateStatus({ source: "lichess", message }),
      }).catch(problem => {
        if (!signal.aborted) updateStatus({ source: "lichess", message: "Import stopped", failed: true });
        throw problem;
      }));
    }
    const outcomes = await Promise.allSettled(tasks);
    if (!signal.aborted) {
      const problems = outcomes.flatMap(item => item.status === "rejected"
        ? [item.reason instanceof Error ? item.reason.message : "An import was interrupted."] : []);
      if (problems.length) setImportError(problems.join(" "));
    }
    batch.current = null;
    setImporting(false);
    refresh();
    props.onBatchComplete();
  }

  async function pause() {
    if (!job) return;
    try {
      await pauseArchiveJob(job.id);
      batch.current?.abort();
    } catch {
      setBatchError("Could not pause this job. Please retry.");
    }
  }

  async function cancelJob() {
    if (!job) {
      batch.current?.abort();
      return;
    }
    try {
      await cancelArchiveJob(job.id);
      setJob(null);
      setCounts(null);
      setStatuses([]);
      setBatchError(null);
    } catch {
      setBatchError("Could not cancel this job. Please retry.");
    } finally {
      batch.current?.abort();
    }
  }

  async function runBatch(resume?: ArchiveJob) {
    const target = resume?.selection ?? selection;
    if ((!resume && !canAnalyze) || batch.current) return;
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
            fetched: 0, imported: 0, skipped: 0, failed: 0, analyzed: 0, total: 0 }),
        });
        setJob(null);
        setStatuses([]);
        return;
      }
      if (!estimate) return;
      const done = await streamBatchImport({ ...requestFor(estimate.matching_games), limit: estimate.matching_games, saved_only: true }, {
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
      setBatchRunning(false);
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
    provider, model, spend, atCap, hasUsername, estimate, batchRunning, progress,
    result, batchError, canAnalyze, runBatch, scope, setScope, preset, setPreset,
    count, custom, setCustom, bulk, statuses, job, counts, cancelJob, pause, busy,
    saved, selected, importing, imported, importError, canImport, runImport,
  };
}

export type Stats = ReturnType<typeof useStats>;
