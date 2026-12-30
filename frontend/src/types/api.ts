// Single source of truth mirror of backend/app/schemas.py (Pydantic v2).

export const DEFAULT_HASH_MB = 64;
export const MAX_FOCUSED_DEPTH = 24;
export const MAX_LINE_PLIES = 8;

export type EloBand = "<1000" | "1000-1400" | "1400-1800" | "1800-2200" | "2200+";
export type DrillStage = "4h" | "1d" | "3d" | "1w" | "2w" | "1m";

export type Side = "white" | "black";
export type GamePhase = "opening" | "middlegame" | "endgame";
export type ClockBucket = "time_trouble" | "low" | "normal" | "unknown";

export type MoveLabel =
  | "brilliant"
  | "great"
  | "best"
  | "good"
  | "inaccuracy"
  | "mistake"
  | "blunder";

export type TacticalMotifName =
  | "fork"
  | "pin"
  | "skewer"
  | "discovered_attack"
  | "double_check"
  | "hanging_piece"
  | "sacrifice"
  | "back_rank_mate"
  | "smothered_mate"
  | "promotion"
  | "en_passant"
  | "advanced_pawn"
  | "missed_mate";

export type BoardStateRef = "before" | "after";
export type PieceLetter = "P" | "N" | "B" | "R" | "Q" | "K";
export type ArrowColor = "red" | "blue" | "green";
export type ExplanationOutcome =
  | "llm_verified"
  | "llm_retry_verified"
  | "template_fallback";

export interface AnalysisProfile {
  name: string;
  multipv: number;
  depth: number | null;
  nodes: number | null;
  time_seconds: number | null;
  hash_mb: number;
  threads: number;
  show_wdl: boolean;
  eval_file: string | null;
}

export interface EngineLine {
  multipv: number;
  pv: string[];
  cp_white: number | null;
  mate_white: number | null;
  mate_winner: Side | null;
  wdl_white: [number, number, number] | null;
  depth: number;
  seldepth: number | null;
  nodes: number | null;
  nps: number | null;
  time_ms: number | null;
}

export interface PositionAnalysis {
  fen: string;
  profile_name: string;
  engine_version: string;
  engine_sha256: string;
  config_hash: string;
  depth_reached: number;
  lines: EngineLine[];
  cached: boolean;
}

export interface DecisionMetrics {
  expected_points_loss: number | null;
  engine_entropy_bits: number | null;
}

export interface MoveClassification {
  expected_points_loss: number;
  label: MoveLabel;
  symbol: string;
  win_pct_before: number;
  win_pct_after: number;
  win_pct_loss: number;
  accuracy_pct: number;
  is_best_move: boolean;
  is_sacrifice: boolean;
  reason: string;
}

export interface CriticalMomentCandidate extends DecisionMetrics {
  ply: number;
  mover: Side;
  played_uci: string;
  played_san: string;
  best_uci: string;
  best_san: string;
  win_pct_before: number;
  win_pct_after: number;
  win_pct_drop: number;
  win_pct_swing: number;
  mate_changed: boolean;
  impact_score: number;
  label: MoveLabel;
  reason: string;
}

export interface PlyEvaluation extends DecisionMetrics {
  ply: number;
  mover: Side;
  fen_before: string;
  fen_after: string;
  played_uci: string;
  played_san: string;
  best_uci: string;
  best_san: string;
  win_pct_before: number;
  win_pct_after: number;
  win_pct_drop: number;
  win_pct_white_before: number;
  win_pct_white_after: number;
  accuracy_pct: number;
  label: MoveLabel;
  symbol: string;
  is_critical: boolean;
  depth_reached: number;
  eval_before: PositionAnalysis;
  eval_after: PositionAnalysis;
  reason: string;
}

export interface GameAnalysisResult {
  plies: PlyEvaluation[];
  critical_moments: CriticalMomentCandidate[];
  white_accuracy: number | null;
  black_accuracy: number | null;
  engine_version: string;
  fast_cache_hits: number;
  fast_cache_misses: number;
  focused_cache_hits: number;
  focused_cache_misses: number;
}

export interface ImportedMove {
  ply: number;
  uci: string;
  san: string;
  clock_seconds: number | null;
  eval_cp: number | null;
  eval_mate: number | null;
}

export interface ImportedGame {
  game_id: string;
  source: string;
  pgn: string;
  white: string;
  black: string;
  user_color: Side | null;
  result: string;
  time_control: string | null;
  opening_eco: string | null;
  opening_name: string | null;
  created_at: string;
  moves: ImportedMove[];
}

export interface TacticalMotif {
  name: TacticalMotifName;
  side: Side;
  squares: string[];
  target_pieces: string[];
  description_fact: string;
  severity: number;
}

export interface PositionalFactor {
  name: string;
  side: Side;
  before_val: number;
  after_val: number;
  delta: number;
  favors_mover: boolean;
  description_fact: string;
}

export interface CandidateLine {
  rank: number;
  first_move_uci: string;
  first_move_san: string;
  pv_san: string[];
  win_pct: number;
  mate_in: number | null;
  material_delta_cp: number;
  start_board: BoardStateRef;
}

export interface SquareTension {
  square: string;
  occupant: string;
  owner: Side;
  attackers: string[];
  defenders: string[];
  pinned_non_recapturers: string[];
  see_cp: number;
  is_hanging: boolean;
}

export interface PositionalDeltaReport {
  win_delta: number;
  sign_filter_applied: boolean;
  factors: PositionalFactor[];
  suppressed_factors: PositionalFactor[];
  suppressed_factors_count: number;
  piece_tension: SquareTension[];
  pawn_structure_facts: string[];
  file_control_facts: string[];
  outpost_facts: string[];
  king_safety_facts: string[];
}

export interface PositionDossier {
  fen_before: string;
  fen_after: string;
  mover: Side;
  ply: number;
  played_uci: string;
  played_san: string;
  best_uci: string;
  best_san: string;
  win_pct_before: number;
  win_pct_after: number;
  win_pct_drop: number;
  label: MoveLabel;
  game_phase: GamePhase;
  is_book_position: boolean;
  opening_eco: string | null;
  opening_name: string | null;
  clock_seconds: number | null;
  clock_bucket: ClockBucket;
  user_elo: number | null;
  board_before_inventory: Record<string, string[]>;
  board_after_inventory: Record<string, string[]>;
  board_before_summary: string;
  board_after_summary: string;
  contested_squares: SquareTension[];
  tactical_motifs: TacticalMotif[];
  positional_factors: PositionalFactor[];
  suppressed_positional_factors: PositionalFactor[];
  suppressed_factors_count: number;
  top_concepts: string[];
  negative_spatial_facts: string[];
  candidate_lines: CandidateLine[];
  refutation_lines: CandidateLine[];
  recurring_leaks: string[];
}

export interface CitedVariation {
  board_state: BoardStateRef;
  moves_san: string[];
  purpose: "punishment" | "better_plan" | "other";
}

export interface ReferencedPiece {
  board_state: BoardStateRef;
  square: string;
  piece: PieceLetter;
  color: Side;
}

export interface BoardArrow {
  from_sq: string;
  to_sq: string;
  color: ArrowColor;
  board_state: BoardStateRef;
}

export interface CoachingLLMOutput {
  intent_read: string;
  concrete_punishment: string;
  better_plan: string;
  checklist_question: string;
  cited_variations: CitedVariation[];
  referenced_pieces: ReferencedPiece[];
  arrows: BoardArrow[];
}

export interface CoachingExplanation extends CoachingLLMOutput {
  explanation_outcome: ExplanationOutcome;
  explanation_reason: string;
  explanation_model: string;
}

export interface VerificationResult {
  passed: boolean;
  errors: string[];
}

// ---------------------------------------------------------------------------
// FastAPI REST & SSE Contracts
// ---------------------------------------------------------------------------

export interface HealthResponse {
  status: "ok" | "degraded";
  engine_ready: boolean;
  stockfish_version: string;
}

export interface WebsiteEngineAnalysis {
  game_id: string;
  ply: number;
  played_san: string;
  tier: "RULES_ONLY" | "FULL_DETERMINISTIC";
  ranking_verdict: "UNRESOLVED" | "UNAVAILABLE" | "PRACTICALLY_CLOSE" |
    "STABLE_SEARCH_PREFERENCE" | "PROVEN_OUTCOME_DIFFERENCE";
  capabilities: Record<string, "AVAILABLE" | "UNAVAILABLE">;
  degradations: string[];
  sections: {
    section: "summary" | "mechanism" | "recognition_question" | "variations" | "uncertainty";
    heading: string | null;
    text: string;
  }[];
}

export interface SettingsUpdateRequest {
  chesscom_username?: string | null;
  lichess_username?: string | null;
  target_elo_band?: EloBand | null;
  user_elo?: number | null;
}

export interface UserSettingsResponse {
  chesscom_username: string;
  lichess_username: string;
  target_elo_band: EloBand;
  user_elo: number;
  daily_spend_usd: number;
  monthly_spend_usd: number;
  daily_spend_cap_usd: number;
  monthly_spend_cap_usd: number;
}

export interface GameListItem {
  game_id: string;
  source: string;
  white: string;
  black: string;
  user_color: Side | null;
  result: string;
  time_control: string | null;
  opening_eco: string | null;
  opening_name: string | null;
  created_at: string;
  is_analyzed: boolean;
  analyzed_at: string | null;
  white_accuracy: number | null;
  black_accuracy: number | null;
  critical_moments_count: number;
}

export interface GamesListResponse {
  games: GameListItem[];
}

export type RemoteGameSource = "chesscom" | "lichess";
export type ImportSource = "pgn" | RemoteGameSource;

export interface RemoteGamePreview {
  game_id: string;
  source: RemoteGameSource;
  pgn: string;
  white: string;
  black: string;
  user_color: Side | null;
  result: string;
  time_control: string | null;
  opening_eco: string | null;
  opening_name: string | null;
  total_plies: number;
  created_at: string;
  /** The record this browser downloaded from Lichess. Saving sends it unchanged. */
  lichess_row?: LichessRow;
}

export interface LichessRow {
  id: string;
  variant: string;
  createdAt: number;
  pgn: string;
  moves?: string;
  clock?: { initial: number; increment: number };
  opening?: { eco?: string; name?: string };
}

export interface RemoteGamesResponse {
  source: RemoteGameSource;
  username: string;
  games: RemoteGamePreview[];
}

export interface GameImportRequest {
  match?: MatchRevision;
  created_at?: string | null;
  pgn: string;
  source?: ImportSource;
  user_color?: Side | null;
  username?: string | null;
  game_id?: string | null;
  time_control?: string | null;
  opening_eco?: string | null;
  opening_name?: string | null;
  is_ephemeral?: boolean;
}

export interface GameImportResponse {
  game_id: string;
  already_existed: boolean;
  white: string;
  black: string;
  user_color: Side | null;
  result: string;
  opening_eco: string | null;
  opening_name: string | null;
  total_plies: number;
  is_ephemeral?: boolean;
}

export interface PlySummary extends DecisionMetrics {
  game_phase: GamePhase | null;
  ply: number;
  mover: Side;
  played_uci: string;
  played_san: string;
  best_uci: string | null;
  best_san: string | null;
  fen_before: string;
  fen_after: string;
  win_pct_white_before: number | null;
  win_pct_white_after: number | null;
  win_pct_before: number | null;
  win_pct_after: number | null;
  win_pct_drop: number | null;
  accuracy_pct: number | null;
  label: MoveLabel | null;
  symbol: string;
  is_critical: boolean;
  clock_seconds: number | null;
}

export type CoachingVariationOrigin = Pick<
  CriticalMomentRecord, "game_id" | "ply" | "fen_before" | "fen_after"
>;

export interface CriticalMomentRecord {
  game_id: string;
  ply: number;
  fen_before: string;
  fen_after: string;
  played_uci: string;
  played_san: string;
  best_uci: string;
  best_san: string;
  win_pct_before: number;
  win_pct_after: number;
  win_pct_drop: number;
  label: MoveLabel;
  game_phase: GamePhase;
  clock_seconds: number | null;
  dossier: PositionDossier | null;
  coaching: CoachingExplanation | null;
  explanation_outcome: string | null;
  explanation_reason: string | null;
  explanation_model: string | null;
}

export interface GameDetailResponse {
  game_id: string;
  source: string;
  pgn: string;
  white: string;
  black: string;
  user_color: Side | null;
  result: string;
  time_control: string | null;
  opening_eco: string | null;
  opening_name: string | null;
  created_at: string;
  is_analyzed: boolean;
  analyzed_at: string | null;
  engine_version: string | null;
  white_accuracy: number | null;
  black_accuracy: number | null;
  win_pct_series: number[];
  plies: PlySummary[];
  critical_moments: CriticalMomentRecord[];
  is_ephemeral?: boolean;
}

export interface AnalyzeProgressEvent {
  event: "fast_pass_progress" | "focused_pass_progress";
  game_id: string;
  completed: number;
  total: number;
  percent: number;
}

export interface AnalyzeCompleteEvent {
  event: "complete";
  game_id: string;
  white_accuracy: number | null;
  black_accuracy: number | null;
  critical_moments_count: number;
  drills_enqueued: number;
  engine_version: string;
}

export interface AnalyzeErrorEvent {
  event: "error";
  detail: string;
}

export type AnalyzeStreamEvent =
  | AnalyzeProgressEvent
  | AnalyzeCompleteEvent
  | AnalyzeErrorEvent;

export type JobStatus = "queued" | "running" | "complete" | "error";

export interface AnalyzeGameRequest {
  game_id: string;
}

export interface AnalyzeJobStartResponse {
  job_id: string;
  game_id: string;
  status: JobStatus;
  stream_url: string;
  status_url: string;
}

export interface AnalyzeJobStatusResponse {
  job_id: string;
  game_id: string;
  status: JobStatus;
  event:
    | "queued"
    | "fast_pass_progress"
    | "focused_pass_progress"
    | "complete"
    | "error";
  completed: number;
  total: number;
  percent: number;
  result: AnalyzeCompleteEvent | null;
  detail: string | null;
}

export type PlatformScope = "chesscom" | "lichess" | "combined";
export type TimeControlCategory = "rapid" | "blitz" | "bullet" | "classical";
export type RangeMode = "all" | "last_n" | "first_n" | "custom";
export type RangeAnchor = "most_recent" | "first_played";
export type AnalysisMode = "local" | "ai";

export interface RangeSpec {
  mode: RangeMode;
  anchor: RangeAnchor;
  start: number;
  end: number;
  from_date?: string | null;
  to_date?: string | null;
}

export interface BatchImportRequest {
  source?: RemoteGameSource;
  username?: string;
  limit?: number;
  platform_scope?: PlatformScope;
  chesscom_username?: string | null;
  lichess_username?: string | null;
  time_controls?: TimeControlCategory[];
  range_spec?: RangeSpec;
  analysis_mode?: AnalysisMode;
  provider?: "gemini" | "openai" | null;
  model_id?: string | null;
  saved_only?: boolean;
}

export interface StatsEstimateRequest {
  platform_scope: PlatformScope;
  chesscom_username?: string | null;
  lichess_username?: string | null;
  time_controls: TimeControlCategory[];
  range_spec: RangeSpec;
  analysis_mode: AnalysisMode;
  provider?: "gemini" | "openai" | null;
  model_id?: string | null;
  refresh_remote?: boolean;
  known_game_count?: number | null;
}

export interface StatsEstimateResponse {
  matching_games: number;
  total_available_games: number;
  analysis_mode: AnalysisMode;
  provider: "gemini" | "openai" | null;
  model_id: string | null;
  expected_moments_per_game: number;
  input_tokens_per_moment: number;
  ema_output_tokens: number;
  min_output_tokens_per_moment: number;
  max_output_tokens_per_moment: number;
  min_cost_usd: number;
  max_cost_usd: number;
  display_text: string;
  tooltip: string;
}

export interface BatchImportProgressEvent {
  event: "batch_progress";
  stage: "fetching" | "analyzing" | "skipped";
  completed: number;
  total: number;
  percent: number;
  current_game_id: string | null;
  current_game_label: string | null;
  imported_count: number;
  analyzed_count: number;
  skipped_count: number;
}

export interface BatchImportCompleteEvent {
  event: "complete";
  source: PlatformScope;
  username: string;
  fetched_count: number;
  imported_count: number;
  analyzed_count: number;
  skipped_count: number;
  drills_enqueued: number;
}

export type BatchImportStreamEvent =
  | (ExplainResponse & { event: "moment_explained" })
  | BatchImportProgressEvent
  | BatchImportCompleteEvent
  | AnalyzeErrorEvent;

export interface UsageCostBreakdown {
  exact_cost_usd: number;
  input_tokens: number;
  cached_tokens: number;
  output_tokens: number;
  reasoning_or_thought_tokens: number;
  provider?: "gemini" | "openai" | null;
  model_id?: string | null;
  cumulative_spend_usd?: number | null;
}

export interface PricingModelInfo {
  model_id: string;
  provider: "gemini" | "openai";
  display_name: string;
  rates_verified_date: string;
  input_per_1m: number;
  cached_input_per_1m: number;
  output_per_1m: number;
  long_context_threshold: number;
}

export interface PricingCatalogResponse {
  rates_verified_date: string;
  models: PricingModelInfo[];
}

export interface ExplainRequest {
  force_refresh?: boolean;
}

export interface ExplainResponse {
  game_id: string;
  ply: number;
  cached: boolean;
  explanation: CoachingExplanation;
  usage?: UsageCostBreakdown | null;
}

export interface ExplainMomentStreamEvent {
  event: "moment_explained";
  game_id: string;
  ply: number;
  completed: number;
  total: number;
  cached: boolean;
  explanation: CoachingExplanation;
  usage?: UsageCostBreakdown | null;
}

export interface ExplainStreamCompleteEvent {
  event: "complete";
  game_id: string;
  explained_count: number;
  total_request_cost_usd: number;
  cumulative_spend_usd: number;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

export interface WhatIfRequest {
  fen: string;
  candidate_move_uci: string;
  user_question?: string;
  chat_history?: ChatMessage[];
}

export interface WhatIfResponse {
  expected_points_loss: number | null;
  game_id: string;
  fen_before: string;
  fen_after: string;
  candidate_move_uci: string;
  candidate_move_san: string;
  best_move_uci: string;
  best_move_san: string;
  win_pct_before: number;
  win_pct_after: number;
  win_pct_drop: number;
  label: MoveLabel;
  answer: string;
  arrows: BoardArrow[];
  dossier: PositionDossier;
  explanation: CoachingExplanation;
  usage?: UsageCostBreakdown | null;
}

export interface LeakBucketStat {
  key: string;
  total_win_pct_lost: number;
  occurrences: number;
  avg_win_pct_lost: number;
}

export interface OpeningLeakStat {
  eco: string | null;
  opening_name: string;
  side: Side;
  total_win_pct_lost: number;
  occurrences: number;
  avg_win_pct_lost: number;
}

export type LeakTrend =
  | "improving"
  | "worsening"
  | "stable"
  | "insufficient_history";

export interface LeakRollingComparison {
  leak_key: string;
  game_phase: GamePhase;
  motif: string;
  total_win_pct_lost: number;
  total_occurrences: number;
  recent_games_count: number;
  recent_win_pct_lost: number;
  recent_avg_per_game: number;
  recent_occurrences: number;
  earlier_games_count: number;
  earlier_win_pct_lost: number;
  earlier_avg_per_game: number;
  earlier_occurrences: number;
  delta_per_game: number;
  trend: LeakTrend;
}

export interface AccuracyPoint {
  game_id: string;
  created_at: string;
  raw_accuracy: number;
  estimate: number;
  variance: number | null;
}

export interface LeakPosterior {
  leak_key: string;
  game_phase: GamePhase;
  motif: string;
  error_games: number;
  success_games: number;
  posterior_error_rate: number;
  lower_bound_95: number;
}

export interface ModelUsage {
  provider: "gemini" | "openai";
  model_id: string;
  funding: "server" | "byok";
  calls: number;
  input_tokens: number;
  cached_tokens: number;
  output_tokens: number;
  reasoning_tokens: number | null;
  cost_usd: number;
}

export interface LeaksAnalyticsResponse {
  model_usage: ModelUsage[];
  accuracy_history: AccuracyPoint[];
  process_variance: number | null;
  measurement_variance: number | null;
  leak_posteriors: LeakPosterior[];
  total_games_analyzed: number;
  overall_avg_accuracy: number | null;
  total_critical_moments: number;
  total_win_pct_lost: number;
  by_game_phase: LeakBucketStat[];
  by_opening: LeakBucketStat[];
  opening_leaks: OpeningLeakStat[];
  by_motif: LeakBucketStat[];
  by_positional_weakness: LeakBucketStat[];
  by_clock_bucket: LeakBucketStat[];
  top_leaks_rolling: LeakRollingComparison[];
}

export interface DrillMemory {
  stability_days: number;
  difficulty: number;
  retrievability: number;
  last_review: string;
  state: string;
}

export interface DueDrillItem {
  memory: DrillMemory | null;
  drill_id: string;
  game_id: string;
  ply: number;
  fen: string;
  best_uci: string;
  best_san: string | null;
  played_san: string | null;
  mover: Side;
  motif: string | null;
  game_phase: string | null;
  opening_name: string | null;
  white: string | null;
  black: string | null;
  win_pct_drop: number | null;
  stage: string;
  next_due_at: string;
  times_passed: number;
  times_failed: number;
}

export interface DueDrillsResponse {
  next_review_at: string | null;
  total_due: number;
  drills: DueDrillItem[];
}

export interface DrillAttemptRequest {
  move_uci: string;
  expected_due_at?: string;
  assisted?: boolean;
}

export interface DrillAttemptResponse {
  rating: "good" | "again";
  memory: DrillMemory | null;
  drill_id: string;
  passed: boolean;
  submitted_uci: string;
  submitted_san: string;
  best_uci: string;
  best_san: string;
  previous_stage: string;
  new_stage: string;
  next_due_at: string;
  times_passed: number;
  times_failed: number;
  win_pct_loss_vs_best: number | null;
}

// ---------------------------------------------------------------------------
// Live Sparring & Spot64 Zero-Prose Take-Back Coach Contracts
// ---------------------------------------------------------------------------

export type SparringEngineChoice = "stockfish_local";

export type SparringMoveSource =
  | "opening_book_weakness"
  | "stockfish_local"
  | "stockfish_fallback";

export interface Spot64FrameSelection {
  frame_ids: number[];
}

export interface Spot64Frame {
  frame_id: number;
  category: string;
  text: string;
  board_state: BoardStateRef;
}

export interface Spot64Hint {
  selected_frame_ids: number[];
  selected_frames: Spot64Frame[];
  candidate_frames_count: number;
  selection_source: "gemini" | "deterministic_fallback";
  fallback_reason: string | null;
  model_name: string;
  played_san: string;
  best_move_uci: string;
  best_move_san: string;
  win_pct_before: number;
  win_pct_after: number;
  win_pct_drop: number;
  refutation_san: string | null;
  arrows: BoardArrow[];
}

export interface SparringStartRequest {
  save_match?: boolean;
  coach_id?: string;
  zero_personality?: boolean;
  token_cap?: number;
  speak_to_me?: boolean;
  context_window_tokens?: number | null;
  user_color?: Side;
  bot_elo?: number;
  target_weakest_openings?: boolean;
  live_take_back_coach?: boolean;
  engine_choice?: SparringEngineChoice;
  defer_bot_move?: boolean;
  bot_move_uci?: string;
  bot_move_source?: SparringEngineChoice;
}

export interface SparringStartResponse {
  session_id: string;
  user_color: Side;
  bot_elo: number;
  target_weakest_openings: boolean;
  live_take_back_coach: boolean;
  fen: string;
  turn: Side;
  moves_uci: string[];
  moves_san: string[];
  pgn: string;
  awaiting_client_reply?: boolean;
  bot_move_uci: string | null;
  bot_move_san: string | null;
  bot_move_source: SparringMoveSource | null;
  targeted_opening_name: string | null;
  targeted_opening_eco: string | null;
  opening_name: string | null;
  opening_eco: string | null;
  is_book_position: boolean;
  game_over: boolean;
  result: string;
  termination: string | null;
}

// ---------------------------------------------------------------------------
// Phase 2: Persistent Authentication & Encrypted BYOK Wallet Contracts
// ---------------------------------------------------------------------------

export interface AuthUser {
  user_id: string;
  username: string;
  is_admin: boolean;
  avatar_url: string | null;
  tos_version: string;
  privacy_version: string;
  tos_accepted_at: string;
  terms_version: string;
  terms_accepted_at: string;
  created_at: string;
}

export interface AuthSessionResponse {
  authenticated: boolean;
  user: AuthUser | null;
}

export interface RegisterResponse extends AuthSessionResponse {
  recovery_codes: string[];
}

export interface RegisterRequest {
  username: string;
  password: string;
  altcha: string;
  terms_accepted: boolean;
}

export interface LoginRequest {
  username: string;
  altcha: string;
  password: string;
}

export interface ProfileUpdateRequest {
  username?: string | null;
  avatar_url?: string | null;
}

export interface ChangePasswordRequest {
  current_password: string;
  new_password: string;
  altcha: string;
}

export interface ResetPasswordRequest {
  username: string;
  recovery_code: string;
  new_password: string;
  altcha: string;
}

export interface DeleteAccountRequest {
  password: string;
  altcha: string;
}

export interface AuthStatusResponse {
  status: string;
}

type ArchiveValue = string | number | boolean | null | ArchiveValue[] | { [key: string]: ArchiveValue };

export interface ChessHistoryArchive {
  version: 1;
  user_id: string;
  username: string;
  archived_at: string;
  games: Record<string, ArchiveValue>[];
  analysis: Record<string, ArchiveValue>[];
  moments: Record<string, ArchiveValue>[];
  drills: Record<string, ArchiveValue>[];
  stats: LeaksAnalyticsResponse;
}

export interface WalletKeyStatus {
  spent_usd: number;
  provider: "gemini" | "openai";
  connected: boolean;
  key_last4: string | null;
  budget_cap_usd: number | null;
  updated_at: string | null;
}

export interface WalletKeysResponse {
  storage_mode: "encrypted_db";
  keys: {
    gemini: WalletKeyStatus;
    openai: WalletKeyStatus;
  };
}

export interface WalletKeyUpsertRequest {
  api_key?: string | null;
  budget_cap_usd?: number | null;
}


export interface MatchRevision {
  session_id: string;
  revision: number;
}

export interface SavedMatch extends MatchRevision {
  settings: SparringStartRequest;
  position: SparringStartResponse | SparringMoveResponse;
}

export interface SparringMoveRequest {
  match?: MatchRevision;
  coach_id?: string;
  zero_personality?: boolean;
  token_cap?: number;
  speak_to_me?: boolean;
  context_window_tokens?: number | null;
  fen: string;
  move_uci: string;
  user_color?: Side;
  bot_elo?: number;
  target_weakest_openings?: boolean;
  live_take_back_coach?: boolean;
  allow_blunder?: boolean;
  moves_uci?: string[];
  engine_choice?: SparringEngineChoice;
  defer_bot_move?: boolean;
  bot_move_uci?: string;
  bot_move_source?: SparringEngineChoice;
}

export interface CoachRegistryEntry {
  id: string;
  name: string;
  tagline: string;
  avatar_url: string;
  category: "bot" | "ai_coach";
  is_ai_persona: boolean;
  engine_config: { engine_type: "stockfish"; default_elo: number };
  personality_prompt: string | null;
  proactive_triggers: string[];
  status: "active" | "coming_soon";
  min_context_tokens: number | null;
}

export interface SparringMoveResponse {
  fen_before: string;
  fen_after_user: string;
  fen: string;
  turn: Side;
  user_move_uci: string;
  user_move_san: string;
  take_back_triggered: boolean;
  take_back_hint: Spot64Hint | null;
  awaiting_client_reply?: boolean;
  user_win_pct_drop: number | null;
  user_move_label: MoveLabel | null;
  bot_move_uci: string | null;
  bot_move_san: string | null;
  bot_move_source: SparringMoveSource | null;
  targeted_opening_name: string | null;
  targeted_opening_eco: string | null;
  moves_uci: string[];
  moves_san: string[];
  pgn: string;
  opening_name: string | null;
  opening_eco: string | null;
  is_book_position: boolean;
  game_over: boolean;
  result: string;
  termination: string | null;
}

export interface ArchiveSelection {
  task: "both" | "import" | "analyze";
  platform_scope: PlatformScope;
  chesscom_username: string | null;
  lichess_username: string | null;
  count: number | null;
  time_controls: TimeControlCategory[];
  from_date: string | null;
  to_date: string | null;
}

export interface SavedGameCounts {
  matching: number;
  unanalyzed: number;
}

export interface ImportCounts {
  imported: number;
  skipped: number;
  failed: number;
}

export interface LichessSaveResult extends ImportCounts {
  game_ids: Record<string, string>;
}

export interface ArchiveCounts extends ImportCounts {
  fetched: number;
  total: number;
  analyzed: number;
}

export interface ArchiveJob extends ArchiveCounts {
  id: string;
  selection: ArchiveSelection;
  running: boolean;
}

export interface ArchiveStatus {
  source: RemoteGameSource;
  message: string;
  failed?: boolean;
}

export interface ConceptExposureItem {
  concept_id: string;
  opportunities: number;
  errors: number;
  conditional_error_rate: number | null;
  game_balanced_error_rate: number | null;
  recency_weighted_error_rate: number | null;
  within_game_correlation: number | null;
  wilson_ci_95: [number, number] | null;
  severity_sum: number;
  distinct_games: number;
  weakness_declared: boolean;
  suppression_reason: string | null;
}

export interface DueReviewItem {
  exercise_id: string;
  due_at: number;
}

export interface PlayerModelResponse {
  enabled: boolean;
  longitudinal_consent: boolean;
  concepts: ConceptExposureItem[];
  due_reviews: DueReviewItem[];
}

export interface PlayerModelEraseResponse {
  deleted_records: number;
  erased: true;
}

export interface MatchSettingsUpdate extends MatchRevision {
  zero_personality: boolean;
  speak_to_me: boolean;
  token_cap: number;
  context_window_tokens: number | null;
}

export interface CoachChatMessage {
  role: "coach" | "player";
  text: string;
  kind: string;
  ply: number;
}

export interface CoachChatState {
  messages: CoachChatMessage[];
  tokens_used_game: number;
  tokens_cap_game: number;
  min_context_tokens: number;
  context_window_tokens: number;
}

export interface CoachChatReply {
  usage?: UsageCostBreakdown | null;
  status: "ok" | "cap_reached" | "withheld" | "empty" | "no_trigger";
  reply_text: string;
  tokens_used_turn: number;
  tokens_used_game: number;
  tokens_cap_game: number;
  ai_generated: boolean;
  trigger: string | null;
}

export interface CoachVoiceResponse {
  usage?: UsageCostBreakdown | null;
  styled_text: string;
  applied: boolean;
  reason: string;
  tokens_used: number;
  cost_usd: number;
  ai_generated: boolean;
}

export interface DeploymentConfig {
  engine_execution_mode: "local" | "client_wasm";
  engine_cdn_base_url: string;
  cross_origin_isolation: boolean;
}

export interface BrowserEvaluation {
  fen: string;
  lines: {
    multipv: number;
    depth: number;
    cp?: number;
    mate?: number;
    wdl?: [number, number, number];
    pv: string[];
  }[];
}


export interface GeminiKeyTier {
  tier: "paid" | "free" | "unknown";
  detail: string;
  usage: UsageCostBreakdown | null;
}

export type TablebaseOutcome = "win" | "cursed-win" | "draw" | "blessed-loss" | "loss" | "unclear";

export interface CloudLine {
  moves_san: string[];
  cp: number | null;
  mate: number | null;
}

export interface PositionReference {
  fen: string;
  cloud: { status: "found" | "not_found" | "unavailable"; depth: number | null; lines: CloudLine[] };
  tablebase: {
    status: "found" | "not_applicable" | "unavailable";
    outcome: TablebaseOutcome | null;
    dtz: number | null;
    moves: { san: string; uci: string; outcome: TablebaseOutcome; dtz: number | null }[];
  };
}
