"""23. Google Gemini strict communication-plan selector adapter (REQ-028).

Supports both `client.models.generate_content(...)` with `GenerateContentConfig` and
`client.interactions.create(...)` via configurable `adapter_mode`:
- Sends exact verbatim Section 10 system instruction (`VERBATIM_SELECTOR_SYSTEM_PROMPT`).
- Includes `transform_schema_for_gemini` bounding enum counts tightly and optionally
  stripping `additionalProperties` when a pinned model requires it.
- Handles `MAX_TOKENS`, `SAFETY`, and `RECITATION` finish reasons as explicit failures.
- Accepts opaque API key strings (including post-May-2026 `AQ.` keys without assuming `AIza`).
- Tracks exact live USD cost from `prompt_token_count`, `cached_content_token_count`,
  `candidates_token_count`, and `thoughts_token_count` (billing thoughts at output rate).
"""

from __future__ import annotations

import copy
import json
import os
import httpx
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from chess_coach.comm_plan.accounting import (
    RateBinding, UsageUnavailable, bind_rate, count, field as _attr_or_key, priced_usage,
    validate_response_model,
)
from chess_coach.comm_plan.deterministic_adapter import (
    PlanSelectionBinding,
    ProviderRejectedError,
    ProviderTransientError,
    SelectionOutcome,
    SpendCircuitBreaker,
    UsageAccounting,
    VERBATIM_SELECTOR_SYSTEM_PROMPT,
    parse_selector_json,
    run_selector_with_guardrails,
)
from chess_coach.config import Price, load_settings
from chess_coach.contracts.communication import ExplanationPlan

_BLOCKED_FINISH_REASONS: frozenset[str] = frozenset({"MAX_TOKENS", "SAFETY", "RECITATION", "PROHIBITED_CONTENT"})


def transform_schema_for_gemini(
    canonical_schema: Mapping[str, Any],
    *,
    strip_additional_properties: bool = False,
    max_enum_values: int = 16,
) -> dict[str, Any]:
    """Transform canonical flat schema for Gemini's grammar subset, bounding enum counts."""
    schema = copy.deepcopy(dict(canonical_schema))
    if strip_additional_properties:
        schema.pop("additionalProperties", None)
    props = schema.get("properties", {})
    if isinstance(props, dict):
        for prop_name, prop_def in props.items():
            if isinstance(prop_def, dict) and "enum" in prop_def:
                enum_vals = prop_def["enum"]
                if isinstance(enum_vals, list) and len(enum_vals) > max_enum_values:
                    raise ValueError(
                        f"Gemini schema enum for {prop_name!r} exceeds bound {max_enum_values}"
                    )
    return schema


def _gemini_usage(usage_obj: Any, rate: RateBinding) -> UsageAccounting:
    interactions = _attr_or_key(usage_obj, "total_input_tokens") is not None
    if interactions == (_attr_or_key(usage_obj, "prompt_token_count") is not None):
        raise UsageUnavailable("Missing or ambiguous Gemini usage")
    if interactions:
        inputs = count(usage_obj, "total_input_tokens")
        output = count(usage_obj, "total_output_tokens")
        cached = count(usage_obj, "total_cached_tokens", optional=True)
        thoughts = count(usage_obj, "total_thought_tokens", optional=True)
        if count(usage_obj, "total_tool_use_tokens", optional=True):
            raise UsageUnavailable("Unexpected Gemini tool usage")
        total_name = "total_tokens"
    else:
        inputs = count(usage_obj, "prompt_token_count")
        output = count(usage_obj, "candidates_token_count")
        cached = count(usage_obj, "cached_content_token_count", optional=True)
        thoughts = count(usage_obj, "thoughts_token_count", optional=True)
        if count(usage_obj, "tool_use_prompt_token_count", optional=True):
            raise UsageUnavailable("Unexpected Gemini tool usage")
        total_name = "total_token_count"
    billable = output + thoughts
    total = count(usage_obj, total_name, optional=True)
    if _attr_or_key(usage_obj, total_name) is not None:
        if interactions and total == inputs + output:
            if thoughts > output:
                raise UsageUnavailable("Gemini thought count exceeds inclusive output")
            billable = output
            output -= thoughts
        if total != inputs + billable:
            raise UsageUnavailable("Inconsistent Gemini token total")
    return priced_usage(rate, inputs, cached, output, thoughts, billable)


def compute_gemini_usage_cost(usage_obj: Any, rate: Price) -> UsageAccounting:
    binding = bind_rate(load_settings().providers, "gemini", rate=rate)
    return _gemini_usage(usage_obj, binding)


def _gemini_payload(response: Any, usage: UsageAccounting) -> tuple[dict[str, Any], UsageAccounting]:
    # Check candidates finish_reason for MAX_TOKENS / SAFETY / RECITATION
    candidates = _attr_or_key(response, "candidates", None) or []
    for cand in candidates:
        fr = _attr_or_key(cand, "finish_reason", None)
        fr_str = str(getattr(fr, "value", fr) or "").upper()
        for blocked in _BLOCKED_FINISH_REASONS:
            if blocked in fr_str:
                raise ProviderRejectedError(f"gemini_finish_reason:{blocked}", usage)

    # Check interactions-style status if present
    status = str(_attr_or_key(response, "status", "") or "").upper()
    if status in ("FAILED", "INCOMPLETE", "CANCELLED"):
        raise ProviderRejectedError(f"gemini_status:{status}", usage)

    raw_text = _attr_or_key(response, "text", None)
    if not isinstance(raw_text, str) or not raw_text.strip():
        raw_text = _attr_or_key(response, "output_text", None)
    if not isinstance(raw_text, str) or not raw_text.strip():
        outputs = _attr_or_key(response, "outputs", None) or []
        for out in outputs:
            t = _attr_or_key(out, "text", None)
            if isinstance(t, str) and t.strip():
                raw_text = t
                break
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ProviderRejectedError("gemini_empty_output", usage)

    try:
        parsed = parse_selector_json(raw_text)
    except ValueError as exc:
        raise ProviderRejectedError("gemini_invalid_json", usage) from exc
    return parsed, usage


class GeminiSelectorAdapter:
    """Google Gemini selector supporting generate_content and interactions modes + opaque keys (incl. AQ.)."""

    def __init__(
        self,
        *,
        client: Any | None = None,
        api_key: str | None = None,
        model: str | None = None,
        rate: Price | None = None,
        adapter_mode: Literal["generate_content", "interactions"] = "generate_content",
        strip_additional_properties: bool = False,
        max_output_tokens: int = 512,
        timeout_seconds: float | None = None,
        authorize_live_spend: bool = False,
    ) -> None:
        settings = load_settings()
        self._provider_config = settings.providers
        self._external_client = client is None
        self._live_enabled = self._provider_config.enabled or authorize_live_spend
        self._timeout_seconds = timeout_seconds
        self._rate = bind_rate(settings.providers, "gemini", model, rate)
        if type(max_output_tokens) is not int or not 0 < max_output_tokens <= settings.providers.max_output_tokens:
            raise ValueError("Invalid selector output limit")
        self.adapter_mode = adapter_mode
        self.strip_additional_properties = strip_additional_properties
        self.max_output_tokens = max_output_tokens
        # Accept opaque API key strings (both legacy AIza... and post-May-2026 AQ....)
        self._api_key = api_key
        self._client = client

    @property
    def model(self) -> str:
        return self._rate.model

    def close(self) -> None:
        if self._external_client and self._client is not None:
            self._client.close()
            self._client = None

    def _ensure_client(self) -> Any:
        if self._external_client and not self._live_enabled:
            raise ProviderRejectedError("PROVIDER_DISABLED")
        if self._client is not None:
            return self._client
        api_key = self._api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not api_key or not api_key.strip():
            raise ProviderRejectedError("GEMINI_API_KEY_UNAVAILABLE")
        from google import genai  # lazy import so offline mode works cleanly

        http_options = {"retry_options": {"attempts": 1}}
        if self._timeout_seconds is not None:
            http_options["timeout"] = max(1, int(self._timeout_seconds * 1000))
        self._client = genai.Client(api_key=api_key, http_options=http_options)
        return self._client

    def _invoke(
        self,
        sanitized_input: dict[str, Any],
        canonical_schema: dict[str, Any],
    ) -> tuple[dict[str, Any], UsageAccounting]:
        client = self._ensure_client()
        gemini_schema = transform_schema_for_gemini(
            canonical_schema,
            strip_additional_properties=self.strip_additional_properties,
        )
        payload_str = json.dumps(sanitized_input, separators=(",", ":"), sort_keys=True)

        try:
            if self.adapter_mode == "interactions":
                response = client.interactions.create(
                    model=self._rate.model,
                    system_instruction=VERBATIM_SELECTOR_SYSTEM_PROMPT,
                    input=payload_str,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": gemini_schema,
                    },
                    generation_config={"max_output_tokens": self.max_output_tokens},
                    store=False,
                )
            else:
                config_obj: dict[str, Any] = {
                    "system_instruction": VERBATIM_SELECTOR_SYSTEM_PROMPT,
                    "response_mime_type": "application/json",
                    "response_json_schema": gemini_schema,
                    "max_output_tokens": self.max_output_tokens,
                }
                response = client.models.generate_content(
                    model=self._rate.model,
                    contents=payload_str,
                    config=config_obj,
                )
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, httpx.TimeoutException):
                raise TimeoutError("Gemini selector timed out") from exc
            code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
            if isinstance(code, int) and (code == 429 or 500 <= code < 600):
                raise ProviderTransientError(code, str(exc)) from exc
            raise
        validate_response_model(response, self._rate, "model_version")
        validate_response_model(response, self._rate, "model")
        meta = _attr_or_key(response, "usage")
        if meta is None:
            meta = _attr_or_key(response, "usage_metadata")
        usage = _gemini_usage(meta, self._rate)
        try:
            return _gemini_payload(response, usage)
        except ProviderRejectedError:
            raise
        except Exception as exc:
            raise ProviderRejectedError("gemini_invalid_response", usage) from exc

    def select_plan(
        self,
        *,
        candidate_plans: Sequence[ExplanationPlan],
        binding: PlanSelectionBinding,
        learner_tier: str = "intermediate",
        topic_tags_by_plan: Mapping[str, Sequence[str]] | None = None,
        preferred_detail_level: int | None = None,
        preferred_style_id: str | None = None,
        breaker: SpendCircuitBreaker | None = None,
        max_retries: int = 2,
    ) -> SelectionOutcome:
        if breaker is None or (self._external_client and not self._live_enabled):
            breaker = SpendCircuitBreaker()
        return run_selector_with_guardrails(
            provider_name="gemini",
            invoke_provider=self._invoke,
            rate=self._rate,
            max_input_tokens=self._provider_config.max_input_tokens,
            max_output_tokens=self.max_output_tokens,
            candidate_plans=candidate_plans,
            binding=binding,
            learner_tier=learner_tier,
            topic_tags_by_plan=topic_tags_by_plan,
            preferred_detail_level=preferred_detail_level,  # type: ignore[arg-type]
            preferred_style_id=preferred_style_id,
            breaker=breaker,
            max_retries=min(max_retries, self._provider_config.max_retries),
        )


__all__ = [
    "GeminiSelectorAdapter",
    "compute_gemini_usage_cost",
    "transform_schema_for_gemini",
]
