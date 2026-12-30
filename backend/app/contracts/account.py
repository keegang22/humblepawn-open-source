"""Health, settings, accounts and encrypted key metadata."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool

from backend.app.contracts.common import EloBand
from backend.app.contracts.stats import LeaksAnalyticsResponse


class HealthResponse(BaseModel):
    """Engine readiness and Stockfish version payload."""

    model_config = ConfigDict(frozen=True)

    status: Literal["ok", "degraded"]
    engine_ready: bool
    stockfish_version: str
    engine_execution_mode: Literal["local", "client_wasm"] = "local"


class DeploymentConfig(BaseModel):
    """What the browser needs to know about where engines run."""

    model_config = ConfigDict(frozen=True)

    engine_execution_mode: Literal["local", "client_wasm"]
    engine_cdn_base_url: str
    cross_origin_isolation: bool


class SettingsUpdateRequest(BaseModel):
    """Partial update payload for persisted user coaching settings."""

    model_config = ConfigDict(extra="forbid")

    chesscom_username: str | None = None
    lichess_username: str | None = None
    target_elo_band: EloBand | None = None
    user_elo: int | None = Field(default=None, ge=100, le=3500)


class UserSettingsResponse(BaseModel):
    """Current user settings together with UTC daily/monthly Gemini API spend."""

    model_config = ConfigDict(frozen=True)

    chesscom_username: str
    lichess_username: str
    target_elo_band: EloBand
    user_elo: int
    daily_spend_usd: float = Field(ge=0.0)
    monthly_spend_usd: float = Field(ge=0.0)
    daily_spend_cap_usd: float = Field(ge=0.0)
    monthly_spend_cap_usd: float = Field(ge=0.0)


class AuthUser(BaseModel):
    """Public profile returned for the authenticated account (never includes secrets)."""

    model_config = ConfigDict(frozen=True)

    user_id: str
    username: str
    is_admin: bool = False
    avatar_url: str | None = None
    tos_version: str
    privacy_version: str
    tos_accepted_at: str
    terms_version: str
    terms_accepted_at: str
    created_at: str


class AuthSessionResponse(BaseModel):
    """Session state returned by /api/auth/me, /login, /register, and /profile."""

    model_config = ConfigDict(frozen=True)

    authenticated: bool
    user: AuthUser | None = None


class RegisterResponse(AuthSessionResponse):
    recovery_codes: list[str] = Field(min_length=10, max_length=10)


class RegisterRequest(BaseModel):
    """Username-only registration with bot verification and clickwrap acceptance."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    altcha: str = Field(min_length=1, max_length=8192)
    terms_accepted: StrictBool = False
    accepted_tos: StrictBool = Field(default=False, json_schema_extra={"deprecated": True})


class LoginRequest(BaseModel):
    """Username and password sign-in with bot verification."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    altcha: str = Field(min_length=1, max_length=8192)
    password: str = Field(min_length=1, max_length=256)


class ProfileUpdateRequest(BaseModel):
    """Partial update for authenticated user profile fields."""

    model_config = ConfigDict(extra="forbid")

    username: str | None = Field(default=None, max_length=64)
    avatar_url: str | None = Field(default=None, max_length=512)


class ChangePasswordRequest(BaseModel):
    """Authenticated password rotation requiring current password verification."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)
    altcha: str = Field(min_length=1, max_length=8192)


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    altcha: str = Field(min_length=1, max_length=8192)
    recovery_code: str = Field(min_length=1, max_length=32)
    new_password: str = Field(min_length=1, max_length=256)


class DeleteAccountRequest(BaseModel):
    """Password-confirmed permanent account deletion request."""

    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=256)
    altcha: str = Field(min_length=1, max_length=8192)


class AuthStatusResponse(BaseModel):
    """Generic status confirmation for logout, password change, or account deletion."""

    model_config = ConfigDict(frozen=True)

    status: str


class ChessHistoryArchive(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: Literal[1] = 1
    user_id: str
    username: str
    archived_at: str
    games: list[dict[str, JsonValue]]
    analysis: list[dict[str, JsonValue]]
    moments: list[dict[str, JsonValue]]
    drills: list[dict[str, JsonValue]]
    stats: LeaksAnalyticsResponse


class WalletKeyStatus(BaseModel):
    """Safe metadata for one stored encrypted BYOK key (never contains plaintext or ciphertext)."""

    model_config = ConfigDict(frozen=True)

    provider: Literal["gemini", "openai"]
    connected: bool
    key_last4: str | None = None
    spent_usd: float = Field(default=0, ge=0)
    budget_cap_usd: float | None = Field(default=None, ge=0.0)
    updated_at: str | None = None


class WalletKeysResponse(BaseModel):
    """Safe metadata summary of encrypted BYOK keys for the authenticated account."""

    model_config = ConfigDict(frozen=True)

    storage_mode: Literal["encrypted_db"] = "encrypted_db"
    keys: dict[Literal["gemini", "openai"], WalletKeyStatus]


class WalletKeyUpsertRequest(BaseModel):
    """Save or update an encrypted BYOK key or its optional USD budget cap."""

    model_config = ConfigDict(extra="forbid")

    api_key: str | None = Field(default=None, max_length=512)
    budget_cap_usd: float | None = Field(default=None, ge=0.0, le=100000.0)
