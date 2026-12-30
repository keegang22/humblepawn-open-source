"""Portable database schema shared by SQLite and PostgreSQL."""

from __future__ import annotations

USERS_COLUMNS_SQL = """(
    user_id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    username_lower TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    avatar_url TEXT,
    tos_version TEXT NOT NULL,
    privacy_version TEXT NOT NULL,
    tos_accepted_at TEXT NOT NULL,
    terms_version TEXT,
    terms_accepted_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)"""

SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS users {USERS_COLUMNS_SQL};

CREATE TABLE IF NOT EXISTS public_game_ids (
    owner TEXT NOT NULL,
    identity TEXT NOT NULL,
    game_id TEXT NOT NULL,
    PRIMARY KEY(owner, identity)
);

CREATE TABLE IF NOT EXISTS archive_jobs (
    owner TEXT PRIMARY KEY,
    job_id TEXT NOT NULL UNIQUE,
    selection TEXT NOT NULL,
    checkpoint TEXT NOT NULL,
    lease_until BIGINT NOT NULL,
    paused INTEGER NOT NULL DEFAULT 0,
    worker TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS archive_outcomes (
    job_id TEXT NOT NULL REFERENCES archive_jobs(job_id) ON DELETE CASCADE,
    identity TEXT NOT NULL,
    outcome TEXT NOT NULL,
    PRIMARY KEY(job_id, identity)
);

CREATE TABLE IF NOT EXISTS user_api_keys (
    user_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    encrypted_key TEXT NOT NULL,
    key_last4 TEXT NOT NULL,
    budget_cap_usd REAL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, provider),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    expires_at BIGINT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);

CREATE TABLE IF NOT EXISTS recovery_codes (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    used_at BIGINT,
    PRIMARY KEY (user_id, code_hash)
);

CREATE TABLE IF NOT EXISTS used_altcha_nonces (
    nonce_hash TEXT PRIMARY KEY,
    expires_at BIGINT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_altcha_expiry ON used_altcha_nonces(expires_at);

CREATE TABLE IF NOT EXISTS auth_rate_limits (
    scope TEXT NOT NULL,
    window_start BIGINT NOT NULL,
    attempts INTEGER NOT NULL,
    PRIMARY KEY (scope, window_start)
);

CREATE TABLE IF NOT EXISTS auth_admin_bootstrap (
    slot INTEGER PRIMARY KEY CHECK (slot = 1)
);

CREATE TABLE IF NOT EXISTS games (
    game_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    pgn TEXT NOT NULL,
    white TEXT,
    black TEXT,
    user_color TEXT,
    result TEXT,
    time_control TEXT,
    opening_eco TEXT,
    opening_name TEXT,
    created_at TEXT NOT NULL,
    user_id TEXT,
    is_ephemeral INTEGER NOT NULL DEFAULT 0,
    is_seed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS engine_cache (
    fen TEXT NOT NULL,
    engine_sha256 TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    multipv_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (fen, engine_sha256, config_hash)
);

CREATE TABLE IF NOT EXISTS critical_moments (
    game_id TEXT NOT NULL,
    ply INTEGER NOT NULL,
    fen_before TEXT NOT NULL,
    fen_after TEXT NOT NULL,
    played_uci TEXT NOT NULL,
    played_san TEXT NOT NULL,
    best_uci TEXT NOT NULL,
    best_san TEXT NOT NULL,
    win_pct_before REAL NOT NULL,
    win_pct_after REAL NOT NULL,
    win_pct_drop REAL NOT NULL,
    label TEXT NOT NULL,
    game_phase TEXT NOT NULL,
    clock_seconds REAL,
    dossier_json TEXT,
    coaching_json TEXT,
    explanation_outcome TEXT,
    explanation_reason TEXT,
    explanation_model TEXT,
    user_id TEXT,
    is_ephemeral INTEGER NOT NULL DEFAULT 0,
    is_seed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (game_id, ply),
    FOREIGN KEY (game_id) REFERENCES games(game_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS drill_queue (
    drill_id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL,
    ply INTEGER NOT NULL,
    fen TEXT NOT NULL,
    best_uci TEXT NOT NULL,
    motif TEXT,
    stage TEXT NOT NULL,
    next_due_at TEXT NOT NULL,
    fsrs_card_json TEXT,
    times_passed INTEGER NOT NULL DEFAULT 0,
    times_failed INTEGER NOT NULL DEFAULT 0,
    user_id TEXT,
    is_ephemeral INTEGER NOT NULL DEFAULT 0,
    is_seed INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (game_id) REFERENCES games(game_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS drill_versions (
    drill_id TEXT PRIMARY KEY REFERENCES drill_queue(drill_id) ON DELETE CASCADE,
    answer_json TEXT,
    retired_at TEXT,
    retirement_reason TEXT
);

CREATE TABLE IF NOT EXISTS drill_attempts (
    drill_id TEXT NOT NULL REFERENCES drill_queue(drill_id) ON DELETE CASCADE,
    review_number INTEGER NOT NULL,
    reviewed_at TEXT NOT NULL,
    submitted_uci TEXT,
    passed INTEGER NOT NULL,
    assisted INTEGER NOT NULL,
    previous_stage TEXT NOT NULL,
    new_stage TEXT NOT NULL,
    previous_due_at TEXT NOT NULL,
    next_due_at TEXT NOT NULL,
    previous_card_json TEXT,
    next_card_json TEXT NOT NULL,
    PRIMARY KEY (drill_id, review_number)
);

CREATE TABLE IF NOT EXISTS provider_calls (
    call_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    endpoint TEXT NOT NULL,
    task TEXT NOT NULL,
    user_id TEXT,
    funding TEXT NOT NULL,
    provider TEXT NOT NULL,
    model_name TEXT NOT NULL,
    rate_version TEXT NOT NULL,
    reserved_units BIGINT NOT NULL CHECK (reserved_units > 0),
    cap_units BIGINT,
    status TEXT NOT NULL,
    UNIQUE (request_id, attempt)
);
CREATE INDEX IF NOT EXISTS idx_provider_calls_scope
    ON provider_calls(funding, status, user_id, provider);

CREATE TABLE IF NOT EXISTS api_spend_log (
    call_id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    model_name TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd DOUBLE PRECISION NOT NULL,
    endpoint TEXT NOT NULL,
    user_id TEXT,
    provider TEXT,
    funding TEXT,
    reasoning_tokens INTEGER,
    cost_units BIGINT
);

CREATE TABLE IF NOT EXISTS user_settings (
    user_id TEXT NOT NULL DEFAULT '',
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    is_ephemeral INTEGER NOT NULL DEFAULT 0,
    is_seed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, key)
);

CREATE TABLE IF NOT EXISTS sparring_matches (
    owner_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    match_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sparring_chats (
    owner_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    tokens_used BIGINT NOT NULL CHECK (tokens_used >= 0),
    chat_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS game_analysis (
    game_id TEXT PRIMARY KEY,
    white_accuracy REAL,
    black_accuracy REAL,
    win_pcts_json TEXT NOT NULL,
    ply_summaries_json TEXT NOT NULL,
    engine_version TEXT,
    analyzed_at TEXT NOT NULL,
    FOREIGN KEY (game_id) REFERENCES games(game_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS model_token_stats (
    model_id TEXT NOT NULL,
    task_type TEXT NOT NULL,
    ema_output_tokens REAL NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (model_id, task_type)
);

CREATE TABLE IF NOT EXISTS longitudinal_consent (
    player_id TEXT PRIMARY KEY,
    consent INTEGER NOT NULL CHECK (consent IN (0, 1))
);

CREATE TABLE IF NOT EXISTS longitudinal_opportunities (
    player_id TEXT NOT NULL REFERENCES longitudinal_consent(player_id) ON DELETE CASCADE,
    concept_id TEXT NOT NULL,
    game_id TEXT NOT NULL,
    decision_id TEXT NOT NULL,
    had_error INTEGER NOT NULL CHECK (had_error IN (0, 1)),
    severity DOUBLE PRECISION NOT NULL,
    recorded_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (player_id, concept_id, game_id, decision_id)
);

CREATE TABLE IF NOT EXISTS longitudinal_exercises (
    player_id TEXT NOT NULL REFERENCES longitudinal_consent(player_id) ON DELETE CASCADE,
    exercise_id TEXT NOT NULL,
    concept_id TEXT NOT NULL,
    game_id TEXT NOT NULL,
    record_json TEXT NOT NULL,
    PRIMARY KEY (player_id, exercise_id)
);

CREATE TABLE IF NOT EXISTS longitudinal_reviews (
    player_id TEXT NOT NULL REFERENCES longitudinal_consent(player_id) ON DELETE CASCADE,
    exercise_id TEXT NOT NULL,
    concept_id TEXT NOT NULL,
    card_json TEXT NOT NULL,
    reviewed_at DOUBLE PRECISION NOT NULL,
    due_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (player_id, exercise_id),
    FOREIGN KEY (player_id, exercise_id) REFERENCES longitudinal_exercises(player_id, exercise_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS consumed_grants (
    digest TEXT PRIMARY KEY,
    expires BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS longitudinal_schema (
    version INTEGER PRIMARY KEY CHECK (version = 1)
);

CREATE INDEX IF NOT EXISTS idx_games_created_at ON games(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_critical_moments_game_id ON critical_moments(game_id);
CREATE INDEX IF NOT EXISTS idx_drill_queue_next_due_at ON drill_queue(next_due_at);
CREATE INDEX IF NOT EXISTS idx_drill_queue_game_ply ON drill_queue(game_id, ply);
CREATE INDEX IF NOT EXISTS idx_api_spend_log_timestamp ON api_spend_log(timestamp DESC);
CREATE INDEX IF NOT EXISTS longitudinal_due ON longitudinal_reviews(player_id, due_at, exercise_id);
"""

POST_MIGRATION_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_usage_owner ON api_spend_log(user_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_games_user_scope ON games(user_id, is_ephemeral, is_seed, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_critical_moments_user_scope ON critical_moments(user_id, is_ephemeral, is_seed);
CREATE INDEX IF NOT EXISTS idx_drill_queue_user_scope ON drill_queue(user_id, is_ephemeral, is_seed, next_due_at);
CREATE INDEX IF NOT EXISTS idx_user_api_keys_user_id ON user_api_keys(user_id);
"""
