/** Typed HTTP, SSE, and EventSource API client with cookie-auth credentials and uniform ApiError parsing. */
import type {
  ArchiveCounts, ArchiveJob, ArchiveSelection, ArchiveStatus, LichessRow, LichessSaveResult, SavedGameCounts,
  CoachRegistryEntry,
  AnalyzeCompleteEvent,
  AnalyzeErrorEvent,
  AnalyzeJobStartResponse,
  AnalyzeJobStatusResponse,
  AnalyzeProgressEvent,
  AuthSessionResponse,
  AuthStatusResponse,
  BatchImportCompleteEvent,
  BatchImportProgressEvent,
  BatchImportRequest,
  ChangePasswordRequest,
  ChessHistoryArchive,
  DeleteAccountRequest,
  DrillAttemptRequest,
  DrillAttemptResponse,
  DueDrillsResponse,
  ExplainMomentStreamEvent,
  ExplainRequest,
  ExplainResponse,
  ExplainStreamCompleteEvent,
  GameDetailResponse,
  GameImportRequest,
  GameImportResponse,
  GamesListResponse,
  HealthResponse,
  LeaksAnalyticsResponse,
  LoginRequest,
  MatchRevision,
  SavedMatch,
  PlatformScope,
  PlayerModelEraseResponse,
  PlayerModelResponse,
  PricingCatalogResponse,
  ProfileUpdateRequest,
  RangeSpec,
  RegisterRequest,
  RemoteGamesResponse,
  SettingsUpdateRequest,
  SparringMoveRequest,
  SparringMoveResponse,
  SparringStartRequest,
  SparringStartResponse,
  StatsEstimateRequest,
  StatsEstimateResponse,
  TimeControlCategory,
  UserSettingsResponse,
  RegisterResponse,
  ResetPasswordRequest,
  WalletKeysResponse,
  WalletKeyUpsertRequest,
  CoachChatReply,
  DeploymentConfig,
  CoachChatState,
  CoachVoiceResponse,
  MatchSettingsUpdate,
  GeminiKeyTier,
  PositionReference,
  WebsiteEngineAnalysis,
  WhatIfRequest,
  WhatIfResponse,
} from "../types/api";

import { SITE_URL } from "../config/brand";

// A bundle copied from a split-host deployment must keep launcher credentials local.
// Both bundled deployments serve the UI, bot check, and session cookie at one origin.
const bundled = typeof window !== "undefined" && (
  window.location.origin === SITE_URL ||
  (window.location.port === "8000" && ["127.0.0.1", "localhost", "[::1]"].includes(window.location.hostname))
);
const API_BASE = bundled ? "" : (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/+$/, "");
export const AUTH_CHALLENGE_URL = `${API_BASE}/api/auth/altcha-challenge`;

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function parseErrorDetail(response: Response): Promise<string> {
  // Gateway/server errors often arrive as HTML error pages (e.g. Cloudflare 502),
  // so give 5xx responses a friendly, actionable message instead of raw markup.
  const fallback = response.status >= 500
    ? `The server is temporarily unavailable (${response.status}). Please try again in a moment.`
    : `Request failed (${response.status})`;
  try {
    const text = await response.text();
    if (!text) return fallback;
    try {
      const parsed = JSON.parse(text) as { detail?: unknown; message?: unknown };
      if (typeof parsed.detail === "string" && parsed.detail.trim()) {
        if (response.status === 403 && parsed.detail === "Untrusted request origin.") {
          const local = ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname);
          return local
            ? "The server could not verify this local page. Close any older server window, restart start_coach.bat, and reload the page."
            : "The server could not verify this site. Reopen the official address or contact the site administrator.";
        }
        return parsed.detail;
      }
      if (Array.isArray(parsed.detail) && parsed.detail.length > 0) {
        const first = parsed.detail[0] as { msg?: string };
        if (typeof first?.msg === "string") return first.msg;
      }
      if (typeof parsed.message === "string" && parsed.message.trim()) {
        return parsed.message;
      }
    } catch {
      // Non-JSON body (e.g. a Cloudflare/gateway HTML error page): never surface raw markup.
      return fallback;
    }
    return fallback;
  } catch {
    return fallback;
  }
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: "include",
    headers,
  });
  if (!response.ok) {
    throw new ApiError(await parseErrorDetail(response), response.status);
  }
  return (await response.json()) as T;
}

export function fetchCoaches(signal?: AbortSignal): Promise<CoachRegistryEntry[]> {
  return requestJson<CoachRegistryEntry[]>("/api/coaches", { signal });
}

export function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/health", { signal });
}

export function fetchPricingCatalog(
  signal?: AbortSignal,
): Promise<PricingCatalogResponse> {
  return requestJson<PricingCatalogResponse>("/api/pricing", { signal });
}

export function fetchSettings(
  signal?: AbortSignal,
): Promise<UserSettingsResponse> {
  return requestJson<UserSettingsResponse>("/api/settings", { signal });
}

export function updateSettings(
  payload: SettingsUpdateRequest,
): Promise<UserSettingsResponse> {
  return requestJson<UserSettingsResponse>("/api/settings", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface ListGamesParams {
  analyzedOnly?: boolean;
  limit?: number;
  offset?: number;
  signal?: AbortSignal;
}

export function listGames(
  params: ListGamesParams = {},
): Promise<GamesListResponse> {
  const search = new URLSearchParams();
  if (params.analyzedOnly !== undefined) {
    search.set("analyzed_only", String(params.analyzedOnly));
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const qs = search.toString();
  return requestJson<GamesListResponse>(`/api/games${qs ? `?${qs}` : ""}`, {
    signal: params.signal,
  });
}

export function fetchRemoteChessComGames(
  username: string,
  limit = 20,
  signal?: AbortSignal,
): Promise<RemoteGamesResponse> {
  const encoded = encodeURIComponent(username.trim());
  return requestJson<RemoteGamesResponse>(
    `/api/games/remote/chesscom/${encoded}?limit=${limit}`,
    { signal },
  );
}

export function importGame(
  payload: GameImportRequest,
  signal?: AbortSignal,
): Promise<GameImportResponse> {
  return requestJson<GameImportResponse>("/api/games/import", {
    signal,
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchGameDetail(
  gameId: string,
  signal?: AbortSignal,
): Promise<GameDetailResponse> {
  return requestJson<GameDetailResponse>(
    `/api/games/${encodeURIComponent(gameId)}`,
    { signal },
  );
}

export function fetchEngineAnalysisStatus(signal: AbortSignal): Promise<{ enabled: boolean }> {
  return requestJson("/api/engine-analysis/status", { signal });
}

export function analyzeEngineMove(gameId: string, ply: number, signal: AbortSignal): Promise<WebsiteEngineAnalysis> {
  return requestJson("/api/engine-analysis", { method: "POST", body: JSON.stringify({ game_id: gameId, ply }), signal });
}

export interface AnalyzeStreamHandlers {
  onProgress?: (event: AnalyzeProgressEvent) => void;
  onComplete?: (event: AnalyzeCompleteEvent) => void;
  onError?: (event: AnalyzeErrorEvent) => void;
  signal?: AbortSignal;
}

async function readSseStream(
  response: Response,
  onEvent: (eventName: string, rawData: string) => void,
): Promise<void> {
  if (!response.body) {
    throw new ApiError("SSE stream returned an empty response body.", 500);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  const dispatchBlock = (rawBlock: string): void => {
    const trimmed = rawBlock.trim();
    if (!trimmed) return;

    let eventName = "message";
    const dataLines: string[] = [];

    for (const line of trimmed.split("\n")) {
      if (line.startsWith(":")) continue;
      const colonIdx = line.indexOf(":");
      const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
      const rawValue = colonIdx === -1 ? "" : line.slice(colonIdx + 1);
      const value = rawValue.startsWith(" ") ? rawValue.slice(1) : rawValue;

      if (field === "event") {
        eventName = value;
      } else if (field === "data") {
        dataLines.push(value);
      }
    }

    if (dataLines.length === 0) return;
    onEvent(eventName, dataLines.join("\n"));
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      buffer = buffer.replace(/\r\n/g, "\n");

      let separatorIdx = buffer.indexOf("\n\n");
      while (separatorIdx !== -1) {
        const block = buffer.slice(0, separatorIdx);
        buffer = buffer.slice(separatorIdx + 2);
        dispatchBlock(block);
        separatorIdx = buffer.indexOf("\n\n");
      }
    }

    buffer += decoder.decode();
    buffer = buffer.replace(/\r\n/g, "\n");
    if (buffer.trim()) {
      dispatchBlock(buffer);
    }
  } finally {
    reader.releaseLock();
  }
}

function sleepWithAbort(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = window.setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

async function pollAnalyzeJobStatus(
  statusUrl: string,
  handlers: AnalyzeStreamHandlers,
): Promise<AnalyzeCompleteEvent> {
  while (true) {
    if (handlers.signal?.aborted) {
      throw new DOMException("Aborted", "AbortError");
    }
    const res = await fetch(`${API_BASE}${statusUrl}`, {
      credentials: "include",
      signal: handlers.signal,
    });
    if (!res.ok) {
      throw new ApiError(await parseErrorDetail(res), res.status);
    }
    const job = (await res.json()) as AnalyzeJobStatusResponse;
    if (
      job.status === "running" &&
      (job.event === "fast_pass_progress" || job.event === "focused_pass_progress")
    ) {
      handlers.onProgress?.({
        event: job.event,
        game_id: job.game_id,
        completed: job.completed,
        total: job.total,
        percent: job.percent,
      });
    } else if (job.status === "complete" && job.result) {
      handlers.onComplete?.(job.result);
      return job.result;
    } else if (job.status === "error") {
      const errEvt: AnalyzeErrorEvent = {
        event: "error",
        detail: job.detail || "Analysis job failed.",
      };
      handlers.onError?.(errEvt);
      throw new ApiError(errEvt.detail, 500);
    }
    await sleepWithAbort(1000, handlers.signal);
  }
}

/**
 * Starts an analysis job via POST /api/analyze/game, tries EventSource on
 * /api/jobs/{job_id}/stream first, and automatically falls back to 1-second
 * JSON polling on /api/jobs/{job_id}/status if EventSource fails immediately.
 */
let executionMode: Promise<DeploymentConfig["engine_execution_mode"]> | null = null;

/** Where engines run is fixed for a deployment, so ask once. A failed request is retried. */
function engineExecutionMode(): Promise<DeploymentConfig["engine_execution_mode"]> {
  executionMode ??= requestJson<DeploymentConfig>("/api/config")
    .then(config => config.engine_execution_mode)
    .catch((problem: unknown) => {
      executionMode = null;
      throw problem;
    });
  return executionMode;
}

async function analyzeInBrowser(
  gameId: string, handlers: AnalyzeStreamHandlers,
): Promise<AnalyzeCompleteEvent> {
  const game = await fetchGameDetail(gameId, handlers.signal);
  const { evaluateGame } = await import("../engines/browserEngine");
  const evaluations = await evaluateGame(game.pgn, {
    signal: handlers.signal,
    onProgress: (completed, total) => handlers.onProgress?.({
      event: "fast_pass_progress", game_id: gameId, completed, total,
      percent: Math.round((completed / total) * 100),
    }),
  });
  const done = await requestJson<AnalyzeCompleteEvent>(
    `/api/games/${encodeURIComponent(gameId)}/build-dossiers`,
    { method: "POST", body: JSON.stringify({ evaluations }), signal: handlers.signal },
  );
  handlers.onComplete?.(done);
  return done;
}

export async function streamAnalyzeGame(
  gameId: string,
  handlers: AnalyzeStreamHandlers = {},
): Promise<AnalyzeCompleteEvent> {
  if (await engineExecutionMode() === "client_wasm") return analyzeInBrowser(gameId, handlers);

  const startResponse = await fetch(`${API_BASE}/api/analyze/game`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ game_id: gameId }),
    signal: handlers.signal,
  });

  if (!startResponse.ok) {
    throw new ApiError(await parseErrorDetail(startResponse), startResponse.status);
  }

  const jobStart = (await startResponse.json()) as AnalyzeJobStartResponse;

  if (typeof EventSource === "undefined") {
    return pollAnalyzeJobStatus(jobStart.status_url, handlers);
  }

  return new Promise<AnalyzeCompleteEvent>((resolve, reject) => {
    const es = new EventSource(`${API_BASE}${jobStart.stream_url}`, {
      withCredentials: true,
    });
    let settled = false;

    const cleanup = () => {
      es.close();
      handlers.signal?.removeEventListener("abort", onAbort);
    };

    const onAbort = () => {
      if (settled) return;
      settled = true;
      cleanup();
      reject(new DOMException("Aborted", "AbortError"));
    };

    if (handlers.signal?.aborted) {
      cleanup();
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    handlers.signal?.addEventListener("abort", onAbort, { once: true });

    const handleProgress = (e: MessageEvent<string>) => {
      if (settled) return;
      try {
        const evt = JSON.parse(e.data) as AnalyzeProgressEvent;
        handlers.onProgress?.(evt);
      } catch {
        // Ignore malformed progress frame
      }
    };

    es.addEventListener("fast_pass_progress", handleProgress as EventListener);
    es.addEventListener("focused_pass_progress", handleProgress as EventListener);

    es.addEventListener("complete", ((e: MessageEvent<string>) => {
      if (settled) return;
      settled = true;
      cleanup();
      try {
        const done = JSON.parse(e.data) as AnalyzeCompleteEvent;
        handlers.onComplete?.(done);
        resolve(done);
      } catch (err) {
        reject(err);
      }
    }) as EventListener);

    es.addEventListener("error", ((e: Event) => {
      if (settled) return;
      const msgEvt = e as MessageEvent<string>;
      // Server-sent "error" events carry JSON data; bare network disconnects fall through to es.onerror.
      if (typeof msgEvt.data === "string" && msgEvt.data.trim()) {
        settled = true;
        cleanup();
        try {
          const errEvt = JSON.parse(msgEvt.data) as AnalyzeErrorEvent;
          handlers.onError?.(errEvt);
          reject(new ApiError(errEvt.detail || "Analysis stream failed.", 500));
        } catch {
          reject(new ApiError("Analysis stream failed.", 500));
        }
      }
    }) as EventListener);

    es.onerror = () => {
      if (settled) return;
      settled = true;
      cleanup();
      pollAnalyzeJobStatus(jobStart.status_url, handlers).then(resolve, reject);
    };
  });
}

export interface BatchImportStreamHandlers {
  onMoment?: (event: ExplainResponse) => void;
  onProgress?: (event: BatchImportProgressEvent) => void;
  onComplete?: (event: BatchImportCompleteEvent) => void;
  onError?: (event: AnalyzeErrorEvent) => void;
  byokHeaders?: Record<string, string>;
  signal?: AbortSignal;
}

export async function streamBatchImport(
  payload: BatchImportRequest,
  handlers: BatchImportStreamHandlers = {},
): Promise<BatchImportCompleteEvent> {
  const response = await fetch(`${API_BASE}/api/games/batch-import`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      ...(handlers.byokHeaders ?? {}),
    },
    body: JSON.stringify(payload),
    signal: handlers.signal,
  });

  if (!response.ok) {
    throw new ApiError(await parseErrorDetail(response), response.status);
  }

  let completedEvent: BatchImportCompleteEvent | null = null;
  await readSseStream(response, (eventName, rawData) => {
    const parsed = JSON.parse(rawData) as
      | (ExplainResponse & { event: "moment_explained" })
      | BatchImportProgressEvent
      | BatchImportCompleteEvent
      | AnalyzeErrorEvent;
    const resolvedEvent = parsed.event ?? eventName;

    if (resolvedEvent === "moment_explained") {
      handlers.onMoment?.(parsed as ExplainResponse);
    } else if (resolvedEvent === "batch_progress") {
      handlers.onProgress?.(parsed as BatchImportProgressEvent);
    } else if (resolvedEvent === "complete") {
      const done = parsed as BatchImportCompleteEvent;
      completedEvent = done;
      handlers.onComplete?.(done);
    } else if (resolvedEvent === "error") {
      const errEvt = parsed as AnalyzeErrorEvent;
      handlers.onError?.(errEvt);
      throw new ApiError(errEvt.detail || "Batch import stream failed.", 500);
    }
  });

  if (!completedEvent) {
    throw new ApiError(
      "Batch import stream closed before sending a completion event.",
      500,
    );
  }
  return completedEvent;
}

export function explainMove(
  gameId: string,
  ply: number,
  body: ExplainRequest = {},
  byokHeaders: Record<string, string> = {},
): Promise<ExplainResponse> {
  return requestJson<ExplainResponse>(
    `/api/games/${encodeURIComponent(gameId)}/explain/${ply}`,
    {
      method: "POST",
      headers: byokHeaders,
      body: JSON.stringify(body),
    },
  );
}

interface ExplainStreamHandlers {
  onMoment?: (event: ExplainMomentStreamEvent) => void;
  onComplete?: (event: ExplainStreamCompleteEvent) => void;
  onError?: (event: AnalyzeErrorEvent) => void;
  byokHeaders?: Record<string, string>;
  forceRefresh?: boolean;
  signal?: AbortSignal;
}

export async function streamExplainGame(
  gameId: string,
  handlers: ExplainStreamHandlers = {},
): Promise<ExplainStreamCompleteEvent> {
  const qs = handlers.forceRefresh ? "?force_refresh=true" : "";
  const response = await fetch(
    `${API_BASE}/api/games/${encodeURIComponent(gameId)}/explain-stream${qs}`,
    {
      method: "POST",
      credentials: "include",
      headers: {
        Accept: "text/event-stream",
        ...(handlers.byokHeaders ?? {}),
      },
      signal: handlers.signal,
    },
  );

  if (!response.ok) {
    throw new ApiError(await parseErrorDetail(response), response.status);
  }

  let completedEvent: ExplainStreamCompleteEvent | null = null;
  await readSseStream(response, (eventName, rawData) => {
    const parsed = JSON.parse(rawData) as
      | ExplainMomentStreamEvent
      | ExplainStreamCompleteEvent
      | AnalyzeErrorEvent;
    const resolvedEvent = parsed.event ?? eventName;
    if (resolvedEvent === "moment_explained") {
      handlers.onMoment?.(parsed as ExplainMomentStreamEvent);
    } else if (resolvedEvent === "complete") {
      const done = parsed as ExplainStreamCompleteEvent;
      completedEvent = done;
      handlers.onComplete?.(done);
    } else if (resolvedEvent === "error") {
      const errEvt = parsed as AnalyzeErrorEvent;
      handlers.onError?.(errEvt);
      throw new ApiError(errEvt.detail || "Explain stream failed.", 500);
    }
  });

  if (!completedEvent) {
    throw new ApiError("Explain stream closed before completion.", 500);
  }
  return completedEvent;
}

export function submitWhatIf(
  gameId: string,
  payload: WhatIfRequest,
  byokHeaders: Record<string, string> = {},
): Promise<WhatIfResponse> {
  return requestJson<WhatIfResponse>(
    `/api/games/${encodeURIComponent(gameId)}/what-if`,
    {
      method: "POST",
      headers: byokHeaders,
      body: JSON.stringify(payload),
    },
  );
}

export interface LeaksAnalyticsFilters {
  platform_scope?: PlatformScope;
  time_controls?: TimeControlCategory[];
  range_spec?: RangeSpec;
}

export function fetchLeaksAnalytics(
  filters?: LeaksAnalyticsFilters,
  signal?: AbortSignal,
): Promise<LeaksAnalyticsResponse> {
  const params = new URLSearchParams();
  if (filters?.platform_scope) {
    params.set("platform_scope", filters.platform_scope);
  }
  if (filters?.time_controls && filters.time_controls.length > 0) {
    params.set("time_controls", filters.time_controls.join(","));
  }
  if (filters?.range_spec) {
    params.set("range_mode", filters.range_spec.mode);
    params.set("range_anchor", filters.range_spec.anchor);
    params.set("range_start", String(filters.range_spec.start));
    params.set("range_end", String(filters.range_spec.end));
    const { from_date, to_date } = filters.range_spec;
    if (from_date) params.set("from_date", from_date);
    if (to_date) params.set("to_date", to_date);
  }
  const qs = params.toString();
  return requestJson<LeaksAnalyticsResponse>(
    `/api/analytics/leaks${qs ? `?${qs}` : ""}`,
    { signal },
  );
}

export function estimateStatsCost(
  payload: StatsEstimateRequest,
  signal?: AbortSignal,
): Promise<StatsEstimateResponse> {
  return requestJson<StatsEstimateResponse>("/api/stats/estimate", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export function fetchDueDrills(
  limit = 50,
  signal?: AbortSignal,
): Promise<DueDrillsResponse> {
  return requestJson<DueDrillsResponse>(`/api/drills/due?limit=${limit}`, {
    signal,
  });
}

export function submitDrillAttempt(
  drillId: string,
  payload: DrillAttemptRequest,
): Promise<DrillAttemptResponse> {
  return requestJson<DrillAttemptResponse>(
    `/api/drills/${encodeURIComponent(drillId)}/attempt`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export function fetchCurrentMatch(signal?: AbortSignal): Promise<SavedMatch | null> {
  return requestJson<SavedMatch | null>("/api/sparring/current", { signal });
}

export function undoSparringTurn(match: MatchRevision): Promise<SavedMatch> {
  return requestJson<SavedMatch>("/api/sparring/undo", {
    method: "POST", body: JSON.stringify(match),
  });
}

export function startSparring(
  payload: SparringStartRequest,
): Promise<SparringStartResponse> {
  return requestJson<SparringStartResponse>("/api/sparring/start", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function submitSparringMove(
  payload: SparringMoveRequest,
): Promise<SparringMoveResponse> {
  const checked = payload.live_take_back_coach && !payload.allow_blunder;
  if (checked && await engineExecutionMode() === "client_wasm") {
    const { evaluateTurn } = await import("../engines/browserEngine");
    const evaluations = await evaluateTurn(payload.fen, payload.move_uci);
    return requestJson<SparringMoveResponse>("/api/play-ai/turn", {
      method: "POST",
      body: JSON.stringify({ ...payload, evaluations }),
    });
  }
  return requestJson<SparringMoveResponse>("/api/sparring/move", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchPositionReference(fen: string): Promise<PositionReference> {
  return requestJson<PositionReference>("/api/reference", { method: "POST", body: JSON.stringify({ fen }) });
}

export function testGeminiKey(byokHeaders: Record<string, string>): Promise<GeminiKeyTier> {
  return requestJson<GeminiKeyTier>("/api/coach/test-key", { method: "POST", headers: byokHeaders });
}

export function fetchCoachChat(matchId: string, signal?: AbortSignal): Promise<CoachChatState> {
  return requestJson<CoachChatState>(`/api/play-ai/${matchId}/chat`, { signal });
}

export function sendCoachChat(
  matchId: string, message: string, byokHeaders: Record<string, string>,
): Promise<CoachChatReply> {
  return requestJson<CoachChatReply>(`/api/play-ai/${matchId}/chat`, {
    method: "POST", headers: byokHeaders, body: JSON.stringify({ message }),
  });
}

export function requestCoachComment(
  matchId: string, byokHeaders: Record<string, string>,
): Promise<CoachChatReply> {
  return requestJson<CoachChatReply>(`/api/play-ai/${matchId}/proactive`, {
    method: "POST", headers: byokHeaders,
  });
}

export function updateMatchSettings(payload: MatchSettingsUpdate): Promise<SavedMatch> {
  return requestJson<SavedMatch>(`/api/play-ai/${payload.session_id}/settings`, {
    method: "POST", body: JSON.stringify(payload),
  });
}

export function requestCoachVoice(
  gameId: string, ply: number, coachId: string, byokHeaders: Record<string, string>,
): Promise<CoachVoiceResponse> {
  return requestJson<CoachVoiceResponse>(
    `/api/games/${encodeURIComponent(gameId)}/moments/${ply}/voice`,
    { method: "POST", headers: byokHeaders, body: JSON.stringify({ coach_id: coachId }) },
  );
}

// ---------------------------------------------------------------------------
// Phase 2: Authentication & Encrypted Wallet API Helpers
// ---------------------------------------------------------------------------

export function fetchAuthMe(
  signal?: AbortSignal,
): Promise<AuthSessionResponse> {
  return requestJson<AuthSessionResponse>("/api/auth/me", { signal });
}

export function registerAccount(
  payload: RegisterRequest,
): Promise<RegisterResponse> {
  return requestJson<RegisterResponse>("/api/auth/register", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function loginAccount(
  payload: LoginRequest,
): Promise<AuthSessionResponse> {
  return requestJson<AuthSessionResponse>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function logoutAccount(): Promise<AuthStatusResponse> {
  return requestJson<AuthStatusResponse>("/api/auth/logout", {
    method: "POST",
  });
}

export function updateAuthProfile(
  payload: ProfileUpdateRequest,
): Promise<AuthSessionResponse> {
  return requestJson<AuthSessionResponse>("/api/auth/profile", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function changeAuthPassword(
  payload: ChangePasswordRequest,
): Promise<AuthStatusResponse> {
  return requestJson<AuthStatusResponse>("/api/auth/change-password", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function resetAuthPassword(
  payload: ResetPasswordRequest,
): Promise<AuthStatusResponse> {
  return requestJson<AuthStatusResponse>("/api/auth/reset-password", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function deleteAuthAccount(
  payload: DeleteAccountRequest,
): Promise<AuthStatusResponse> {
  return requestJson<AuthStatusResponse>("/api/auth/account", {
    method: "DELETE",
    body: JSON.stringify(payload),
  });
}

export function fetchWalletKeys(
  signal?: AbortSignal,
): Promise<WalletKeysResponse> {
  return requestJson<WalletKeysResponse>("/api/wallet/keys", { signal });
}

export function fetchGuestHistory(): Promise<ChessHistoryArchive> {
  return requestJson<ChessHistoryArchive>("/api/backup/guest");
}

export function fetchChessHistory(): Promise<ChessHistoryArchive> {
  return requestJson<ChessHistoryArchive>("/api/auth/chess-history");
}

export function upsertWalletKey(
  provider: "gemini" | "openai",
  payload: WalletKeyUpsertRequest,
): Promise<WalletKeysResponse> {
  return requestJson<WalletKeysResponse>(`/api/wallet/keys/${provider}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function deleteWalletKey(
  provider: "gemini" | "openai",
): Promise<WalletKeysResponse> {
  return requestJson<WalletKeysResponse>(`/api/wallet/keys/${provider}`, {
    method: "DELETE",
  });
}

export function currentArchiveJob(signal?: AbortSignal) {
  return requestJson<ArchiveJob | null>("/api/games/archive-job", { signal });
}

export function pauseArchiveJob(id: string) {
  return requestJson("/api/games/archive-job/" + encodeURIComponent(id) + "/pause", { method: "POST" });
}

export function cancelArchiveJob(id: string) {
  return requestJson("/api/games/archive-job/" + encodeURIComponent(id), { method: "DELETE" });
}

export function fetchSavedCounts(selection: ArchiveSelection, signal: AbortSignal) {
  return requestJson<SavedGameCounts>("/api/games/saved-counts", {
    method: "POST", body: JSON.stringify(selection), signal,
  });
}

export function saveLichessGames(username: string, games: LichessRow[], signal?: AbortSignal) {
  return requestJson<LichessSaveResult>("/api/games/import-lichess", {
    method: "POST", body: JSON.stringify({ username, games }), signal,
  });
}

export async function streamArchive(selection: ArchiveSelection, signal: AbortSignal,
  onPlatform: (status: ArchiveStatus) => void,
  job: { id?: string; started: (id: string) => void; counts: (value: ArchiveCounts) => void },
) {
  const path = "/api/games/archive-job" + (job.id ? "?job_id=" + encodeURIComponent(job.id) : "");
  const response = await fetch(API_BASE + path, {
    method: "POST", credentials: "include", signal,
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(selection),
  });
  if (!response.ok) throw new ApiError(await parseErrorDetail(response), response.status);
  let finished = false;
  await readSseStream(response, (name, data) => {
    if (signal.aborted) return;
    const value = JSON.parse(data);
    if (name === "error") throw new ApiError(value.detail, 500);
    if (name === "platform") onPlatform(value);
    if (name === "job") job.started(value.id);
    if (name === "counts") job.counts(value);
    if (name === "finished") finished = true;
  });
  if (!finished) throw new Error("The job was interrupted. Resume to retry.");
}

export function fetchPlayerModel(signal?: AbortSignal): Promise<PlayerModelResponse> {
  return requestJson<PlayerModelResponse>("/api/player-model", { signal });
}

export function setPlayerModelConsent(
  longitudinalConsent: boolean,
): Promise<PlayerModelResponse> {
  return requestJson<PlayerModelResponse>("/api/player-model/consent", {
    method: "PUT",
    body: JSON.stringify({ longitudinal_consent: longitudinalConsent }),
  });
}

export function erasePlayerModel(): Promise<PlayerModelEraseResponse> {
  return requestJson<PlayerModelEraseResponse>("/api/player-model", {
    method: "DELETE",
  });
}
