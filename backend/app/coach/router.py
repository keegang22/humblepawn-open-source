"""Orchestrate verified, personality-free coaching with at most one repair attempt."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Sequence
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException
from openai import OpenAI

from backend.app.coach.prompts import (
    TemplateExplanationProvider,
    build_system_prompt,
    format_dossier_prompt,
)
from backend.app.coach.verifier import verify_coaching_explanation
from backend.app.crypto import KeyVault
from backend.app.db import (
    get_connection,
    get_user_api_key_record,
    init_db,
    byok_spend,
)
from backend.app.pricing import (
    MODEL_PRICING,
    MODEL_PRICING_USD_PER_1M,
    ProviderName,
    TokenCostBreakdown,
    calculate_cost_usd,
    count_local_input_tokens,
)
from backend.app.schemas import CoachingExplanation, CoachingLLMOutput, PositionDossier

from backend.app.coach.providers import (
    _call_gemini_structured, _call_openai_structured, _extract_openai_output_text,
    create_gemini_client, log_transport_failure,
    _strict_openai_json_schema, request_bytes, response_usage,
)
from backend.app.coach.routing import (
    DEFAULT_FAST_MODEL, DEFAULT_REASONING_MODEL, DEFAULT_OPENAI_FAST_MODEL,
    DEFAULT_OPENAI_REASONING_MODEL, RouteDecision, TaskType, _supports_minimal_thinking,
    get_configured_models, select_route,
)
from backend.app.services.spend import (
    DAILY_SPEND_CAP_USD, MONTHLY_SPEND_CAP_USD, _is_spend_cap_reached, get_spend_totals,
    SpendBlocked, reserve_call, settle_call, transport_failed,
)

DEFAULT_REQUEST_TIMEOUT_SECONDS = 30.0


__all__ = [
    "DAILY_SPEND_CAP_USD",
    "DEFAULT_FAST_MODEL",
    "DEFAULT_OPENAI_FAST_MODEL",
    "DEFAULT_OPENAI_REASONING_MODEL",
    "DEFAULT_REASONING_MODEL",
    "MODEL_PRICING",
    "MODEL_PRICING_USD_PER_1M",
    "MONTHLY_SPEND_CAP_USD",
    "RouteDecision",
    "TaskType",
    "calculate_cost_usd",
    "count_local_input_tokens",
    "explain_critical_moment",
    "explain_critical_moment_with_usage",
    "get_configured_models",
    "get_spend_totals",
    "select_route",
]


class _TransportFailure(HTTPException):
    """The provider may have billed a request for which no response arrived."""

    def __init__(self, reason: str) -> None:
        super().__init__(status_code=502, detail="usage_unavailable")
        self.reason = reason


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return text


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate selection field")
    return obj


def _parse_selection(text: str) -> CoachingLLMOutput:
    payload = json.loads(_strip_json_fences(text), object_pairs_hook=_unique_fields)
    draft = CoachingLLMOutput.model_validate(payload, strict=True)
    if draft.model_dump() != payload:
        raise ValueError("Unexpected selection fields")
    return draft


def _build_verified_explanation(
    draft: CoachingLLMOutput,
    dossier: PositionDossier,
    *,
    outcome: Literal["llm_verified", "llm_retry_verified"],
    reason: str,
    model_name: str,
    ordinary_move: bool = False,
) -> CoachingExplanation:
    # Provider text is never evidence. Only validated structured choices cross this boundary.
    local = TemplateExplanationProvider(ordinary_move=ordinary_move).explain(dossier)
    return CoachingExplanation(
        intent_read=local.intent_read,
        concrete_punishment=local.concrete_punishment,
        better_plan=local.better_plan,
        checklist_question=local.checklist_question,
        cited_variations=draft.cited_variations,
        referenced_pieces=draft.referenced_pieces,
        arrows=draft.arrows,
        explanation_outcome=outcome,
        explanation_reason=reason,
        explanation_model=model_name,
    )


def _zero_breakdown(provider: ProviderName, model_id: str) -> TokenCostBreakdown:
    return TokenCostBreakdown(
        exact_cost_usd=0.0,
        input_tokens=0,
        cached_tokens=0,
        output_tokens=0,
        reasoning_or_thought_tokens=0,
        provider=provider,
        model_id=model_id,
    )


def _outbound_prompts(
    dossier: PositionDossier,
    *,
    task_type: TaskType,
    user_question: str | None,
    chat_history: Sequence[dict[str, str]] | None,
    retry_errors: Sequence[str] | None,
) -> tuple[str, str]:
    """Apply the same privacy boundary to both providers and both attempts."""
    what_if = task_type == "what_if" or user_question is not None or chat_history is not None
    return (
        build_system_prompt(
            dossier.user_elo, () if what_if else dossier.recurring_leaks,
            ordinary_move=task_type == "ordinary_move",
        ),
        format_dossier_prompt(
            dossier, retry_errors, what_if=what_if, user_question=user_question,
        ),
    )


def _explain_with_connection(
    dossier: PositionDossier,
    *,
    conn: sqlite3.Connection,
    client: Any | None,
    openai_client: Any | None = None,
    task_type: TaskType,
    timeout_seconds: float,
    now_utc: datetime | None,
    endpoint: str,
    user_question: str | None = None,
    chat_history: Sequence[dict[str, str]] | None = None,
    provider: ProviderName = "gemini",
    model_override: str | None = None,
    byok_api_key: str | None = None,
    user_id: str | None = None,
    key_vault: KeyVault | None = None,
) -> tuple[CoachingExplanation, TokenCostBreakdown]:
    ordinary_move = task_type == "ordinary_move"
    template = TemplateExplanationProvider(ordinary_move=ordinary_move)
    # Reject corrupt local evidence before any provider call or reservation.
    try:
        template.explain(dossier, require_complete_evidence=True)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Coaching evidence failed replay") from exc
    cleaned_byok = (byok_api_key or "").strip() or None
    route = select_route(
        dossier,
        task_type=task_type,
        provider=provider,
        model_override=model_override,
    )

    # Refuse unpriced or cross-provider overrides before spending API tokens.
    if MODEL_PRICING.get(route.model_name, {}).get("provider") != route.provider:
        return (
            template.explain(dossier, explanation_reason="unpriced_model",
                             explanation_model="deterministic-template"),
            _zero_breakdown(route.provider, "deterministic-template"),
        )

    account_cap: float | None = None
    if cleaned_byok is None and user_id and key_vault is not None:
        stored_key_row = get_user_api_key_record(conn, user_id, route.provider)
        if stored_key_row is not None and stored_key_row.get("encrypted_key"):
            try:
                decrypted = key_vault.decrypt(str(stored_key_row["encrypted_key"])).strip()
                if decrypted:
                    cleaned_byok = decrypted
                    account_cap = stored_key_row.get("budget_cap_usd")
            except ValueError:
                return (
                    template.explain(
                        dossier, explanation_reason="stored_key_unavailable",
                        explanation_model="deterministic-template",
                    ),
                    _zero_breakdown(route.provider, "deterministic-template"),
                )

    # BYOK enforces per-account caps; server keys enforce shared daily/monthly caps.
    def over_budget() -> bool:
        if cleaned_byok is None:
            return _is_spend_cap_reached(conn, now_utc=now_utc)
        return (
            account_cap is not None and user_id is not None
            and byok_spend(conn, user_id, route.provider) >= account_cap
        )

    if over_budget():
        return (
            template.explain(
                dossier,
                explanation_reason="spend_cap_reached",
                explanation_model="deterministic-template",
            ),
            _zero_breakdown(route.provider, "deterministic-template"),
        )

    active_gemini_client = client
    active_openai_client = openai_client

    if route.provider == "openai":
        if active_openai_client is None:
            resolved_key = cleaned_byok or os.getenv("OPENAI_API_KEY", "").strip()
            if not resolved_key:
                return (
                    template.explain(
                        dossier,
                        explanation_reason="missing_api_key",
                        explanation_model="deterministic-template",
                    ),
                    _zero_breakdown("openai", "deterministic-template"),
                )
            active_openai_client = OpenAI(api_key=resolved_key)
            active_openai_client.max_retries = 0
    else:
        if active_gemini_client is None:
            # Never validate Gemini keys by AIza prefix: AI Studio AQ. keys are valid.
            resolved_key = cleaned_byok or os.getenv("GEMINI_API_KEY", "").strip()
            if not resolved_key:
                return (
                    template.explain(
                        dossier,
                        explanation_reason="missing_api_key",
                        explanation_model="deterministic-template",
                    ),
                    _zero_breakdown("gemini", "deterministic-template"),
                )
            active_gemini_client = create_gemini_client(resolved_key)

    total_cost = 0.0
    total_input = 0
    total_cached = 0
    total_output = 0
    total_reasoning = 0

    request_id = uuid.uuid4().hex
    schema = CoachingLLMOutput.model_json_schema()
    if route.provider == "openai":
        schema = _strict_openai_json_schema(schema)

    def fallback(reason: str) -> tuple[CoachingExplanation, TokenCostBreakdown]:
        return (
            template.explain(dossier, explanation_reason=reason,
                             explanation_model="deterministic-template"),
            TokenCostBreakdown(
                exact_cost_usd=total_cost, input_tokens=total_input, cached_tokens=total_cached,
                output_tokens=total_output, reasoning_or_thought_tokens=total_reasoning,
                provider=route.provider,
                model_id=route.model_name if total_input else "deterministic-template",
            ),
        )

    last_errors: list[str] = []
    for attempt in range(2):
        system_prompt, user_prompt = _outbound_prompts(
            dossier,
            task_type=task_type,
            retry_errors=last_errors if attempt == 1 else None,
            user_question=user_question,
            chat_history=chat_history,
        )

        try:
            call_id = reserve_call(
                conn, request_id=request_id, attempt=attempt, endpoint=endpoint, user_id=user_id,
                task="what_if" if task_type == "what_if" else "explain_moment",
                byok=cleaned_byok is not None, provider=route.provider, model=route.model_name,
                input_bytes=request_bytes(system_prompt, user_prompt, schema), now_utc=now_utc,
            )
        except SpendBlocked as exc:
            return fallback(str(exc))

        try:
            if route.provider == "openai":
                response = _call_openai_structured(
                    client=active_openai_client,
                    model_name=route.model_name,
                    system_instruction=system_prompt,
                    prompt=user_prompt,
                    timeout_seconds=timeout_seconds,
                )
            else:
                response = _call_gemini_structured(
                    client=active_gemini_client,
                    model_name=route.model_name,
                    thinking_level=route.thinking_level,
                    system_instruction=system_prompt,
                    prompt=user_prompt,
                    timeout_seconds=timeout_seconds,
                )
        except Exception as exc:
            transport_failed(conn, call_id)
            raise _TransportFailure(log_transport_failure(exc)) from None

        try:
            breakdown = settle_call(conn, call_id, response_usage(response))
        except SpendBlocked as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        total_cost = round(total_cost + breakdown.exact_cost_usd, 9)
        total_input += breakdown.input_tokens
        total_cached += breakdown.cached_tokens
        total_output += breakdown.output_tokens
        total_reasoning += breakdown.reasoning_or_thought_tokens

        # Read generated text only after the charge has committed.
        raw_text = (_extract_openai_output_text(response) if route.provider == "openai"
                    else getattr(response, "output_text", None))
        if not isinstance(raw_text, str) or not raw_text.strip():
            last_errors = [f"Empty response text from {route.provider}."]
            continue

        try:
            draft = _parse_selection(raw_text)
        except (ValueError, RecursionError):
            last_errors = ["Structured JSON schema validation failed. Return all required fields."]
            continue

        verification = verify_coaching_explanation(
            draft,
            dossier.fen_before,
            dossier.fen_after,
            dossier.win_pct_drop,
            dossier=dossier,
            ordinary_move=ordinary_move,
        )
        if verification.passed:
            outcome: Literal["llm_verified", "llm_retry_verified"] = (
                "llm_verified" if attempt == 0 else "llm_retry_verified"
            )
            return (
                _build_verified_explanation(
                    draft,
                    dossier,
                    outcome=outcome,
                    reason=f"{outcome}:{route.reason}",
                    model_name=route.model_name,
                    ordinary_move=ordinary_move,
                ),
                TokenCostBreakdown(
                    exact_cost_usd=total_cost,
                    input_tokens=total_input,
                    cached_tokens=total_cached,
                    output_tokens=total_output,
                    reasoning_or_thought_tokens=total_reasoning,
                    provider=route.provider,
                    model_id=route.model_name,
                ),
            )

        # Never echo arbitrary provider strings or board dumps in the next request or card metadata.
        last_errors = [
            error.split(")", 1)[0] + "): recheck board_before and board_after against the dossier."
            if error.startswith("Check ") and ")" in error else
            "Select exact dossier prefixes and matching highlights on their original boards."
            for error in verification.errors[:5]
        ]

    summary_errors = "invalid_selection" if last_errors else "no_selection"
    return fallback(f"verification_failed:{summary_errors}")


def explain_critical_moment_with_usage(
    dossier: PositionDossier,
    *,
    db_path: Path | str | None = None,
    conn: sqlite3.Connection | None = None,
    client: Any | None = None,
    openai_client: Any | None = None,
    task_type: TaskType = "critical_moment",
    timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    now_utc: datetime | None = None,
    endpoint: str = "coach.explain_critical_moment",
    user_question: str | None = None,
    chat_history: Sequence[dict[str, str]] | None = None,
    provider: ProviderName = "gemini",
    model_override: str | None = None,
    byok_api_key: str | None = None,
    user_id: str | None = None,
    key_vault: KeyVault | None = None,
) -> tuple[CoachingExplanation, TokenCostBreakdown]:
    """Route, call Gemini/OpenAI, verify deterministically (<=1 retry), log spend, and return usage."""
    if conn is not None:
        return _explain_with_connection(
            dossier,
            conn=conn,
            client=client,
            openai_client=openai_client,
            task_type=task_type,
            timeout_seconds=timeout_seconds,
            now_utc=now_utc,
            endpoint=endpoint,
            user_question=user_question,
            chat_history=chat_history,
            provider=provider,
            model_override=model_override,
            byok_api_key=byok_api_key,
            user_id=user_id,
            key_vault=key_vault,
        )

    resolved_path = init_db(db_path)
    with closing(get_connection(resolved_path)) as owned_conn, owned_conn:
        return _explain_with_connection(
            dossier,
            conn=owned_conn,
            client=client,
            openai_client=openai_client,
            task_type=task_type,
            timeout_seconds=timeout_seconds,
            now_utc=now_utc,
            endpoint=endpoint,
            user_question=user_question,
            chat_history=chat_history,
            provider=provider,
            model_override=model_override,
            byok_api_key=byok_api_key,
            user_id=user_id,
            key_vault=key_vault,
        )


def explain_critical_moment(
    dossier: PositionDossier,
    *,
    db_path: Path | str | None = None,
    conn: sqlite3.Connection | None = None,
    client: Any | None = None,
    openai_client: Any | None = None,
    task_type: TaskType = "critical_moment",
    timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    now_utc: datetime | None = None,
    endpoint: str = "coach.explain_critical_moment",
    user_question: str | None = None,
    chat_history: Sequence[dict[str, str]] | None = None,
    provider: ProviderName = "gemini",
    model_override: str | None = None,
    byok_api_key: str | None = None,
    user_id: str | None = None,
    key_vault: KeyVault | None = None,
) -> CoachingExplanation:
    """Route, call Gemini/OpenAI, verify deterministically (with <=1 retry), and log spend to SQLite."""
    try:
        explanation, _ = explain_critical_moment_with_usage(
            dossier,
            db_path=db_path,
            conn=conn,
            client=client,
            openai_client=openai_client,
            task_type=task_type,
            timeout_seconds=timeout_seconds,
            now_utc=now_utc,
            endpoint=endpoint,
            user_question=user_question,
            chat_history=chat_history,
            provider=provider,
            model_override=model_override,
            byok_api_key=byok_api_key,
            user_id=user_id,
            key_vault=key_vault,
        )
    except _TransportFailure as exc:
        # This interface returns only an explanation and makes no cost assertion.
        return TemplateExplanationProvider().explain(
            dossier, explanation_reason=exc.reason, explanation_model="deterministic-template",
        )
    return explanation
