"""23. OpenAI Responses API strict communication-plan selector adapter (REQ-028).

Calls `client.responses.create(...)` with:
- Exact verbatim Section 10 system instruction (`VERBATIM_SELECTOR_SYSTEM_PROMPT`).
- Strictly sanitized input payload (never FENs, PGN comments, or player identifiers).
- `text={"format": {"type": "json_schema", "name": "plan_selection", "strict": True, "schema": canonical_schema}}`.
- Explicit handling of `response.status == "incomplete"` and content items with `type == "refusal"`.
- Live exact USD cost accounting from `usage.input_tokens`, `cached_tokens`, `output_tokens`,
  and `reasoning_tokens` (noting OpenAI's `output_tokens` includes reasoning tokens).
"""

from __future__ import annotations

import json
import os
import httpx
from collections.abc import Mapping, Sequence
from typing import Any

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


def _openai_usage(usage_obj: Any, rate: RateBinding) -> UsageAccounting:
    inputs = count(usage_obj, "input_tokens")
    output = count(usage_obj, "output_tokens")
    cached = count(_attr_or_key(usage_obj, "input_tokens_details"), "cached_tokens")
    reasoning = count(_attr_or_key(usage_obj, "output_tokens_details"), "reasoning_tokens")
    total = count(usage_obj, "total_tokens", optional=True)
    if _attr_or_key(usage_obj, "total_tokens") is not None:
        if total != inputs + output:
            raise UsageUnavailable("Inconsistent OpenAI token total")
    return priced_usage(rate, inputs, cached, output, reasoning, output)


def compute_openai_usage_cost(usage_obj: Any, rate: Price) -> UsageAccounting:
    binding = bind_rate(load_settings().providers, "openai", rate=rate)
    return _openai_usage(usage_obj, binding)


def _openai_payload(response: Any, usage: UsageAccounting) -> tuple[dict[str, Any], UsageAccounting]:
    status = _attr_or_key(response, "status", None)
    if status == "incomplete":
        inc = _attr_or_key(response, "incomplete_details", None)
        reason = _attr_or_key(inc, "reason", "unknown") if inc is not None else "unknown"
        reason = reason if reason in ("max_output_tokens", "content_filter") else "unknown"
        raise ProviderRejectedError(f"openai_incomplete:{reason}", usage)

    # Inspect output items for refusals BEFORE trusting output_text
    output_items = _attr_or_key(response, "output", None) or []
    collected_text: list[str] = []
    for item in output_items:
        item_type = _attr_or_key(item, "type", None)
        if item_type == "refusal":
            refusal_msg = _attr_or_key(item, "refusal", "refused")
            raise ProviderRejectedError("openai_refusal", usage)
        content_list = _attr_or_key(item, "content", None) or []
        for part in content_list:
            part_type = _attr_or_key(part, "type", None)
            if part_type == "refusal":
                refusal_msg = _attr_or_key(part, "refusal", "refused")
                raise ProviderRejectedError("openai_refusal", usage)
            if part_type in ("output_text", "text"):
                txt = _attr_or_key(part, "text", None)
                if isinstance(txt, str) and txt.strip():
                    collected_text.append(txt)

    raw_text = _attr_or_key(response, "output_text", None)
    if not isinstance(raw_text, str) or not raw_text.strip():
        raw_text = "".join(collected_text)
    if not raw_text.strip():
        raise ProviderRejectedError("openai_empty_output", usage)

    try:
        parsed = parse_selector_json(raw_text)
    except ValueError as exc:
        raise ProviderRejectedError("openai_invalid_json", usage) from exc
    return parsed, usage


class OpenAISelectorAdapter:
    """OpenAI Responses API selector with strict structured output and live cost tracking."""

    def __init__(
        self,
        *,
        client: Any | None = None,
        api_key: str | None = None,
        model: str | None = None,
        rate: Price | None = None,
        max_input_tokens: int | None = None,
        max_output_tokens: int = 512,
        timeout_seconds: float = 20.0,
        authorize_live_spend: bool = False,
    ) -> None:
        settings = load_settings()
        self._provider_config = settings.providers
        self._external_client = client is None
        self._live_enabled = self._provider_config.enabled or authorize_live_spend
        self._rate = bind_rate(settings.providers, "openai", model, rate)
        self.max_input_tokens = settings.providers.max_input_tokens if max_input_tokens is None else max_input_tokens
        if type(max_output_tokens) is not int or not 0 < max_output_tokens <= settings.providers.max_output_tokens:
            raise ValueError("Invalid selector output limit")
        self.max_output_tokens = max_output_tokens
        self.timeout_seconds = timeout_seconds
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
        api_key = self._api_key or os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise ProviderRejectedError("OPENAI_API_KEY_UNAVAILABLE")
        import openai  # lazy import so offline mode requires no live SDK setup

        self._client = openai.OpenAI(api_key=api_key, timeout=self.timeout_seconds, max_retries=0)
        return self._client

    def _invoke(
        self,
        sanitized_input: dict[str, Any],
        canonical_schema: dict[str, Any],
    ) -> tuple[dict[str, Any], UsageAccounting]:
        client = self._ensure_client()
        try:
            response = client.responses.create(
                model=self._rate.model,
                store=False,
                instructions=VERBATIM_SELECTOR_SYSTEM_PROMPT,
                input=json.dumps(sanitized_input, separators=(",", ":"), sort_keys=True),
                max_output_tokens=self.max_output_tokens,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": "plan_selection",
                        "strict": True,
                        "schema": canonical_schema,
                    }
                },
            )
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc.__cause__, httpx.TimeoutException):
                raise TimeoutError("OpenAI selector timed out") from exc
            status_code = getattr(exc, "status_code", None)
            if isinstance(status_code, int) and (status_code == 429 or 500 <= status_code < 600):
                raise ProviderTransientError(status_code, str(exc)) from exc
            raise
        validate_response_model(response, self._rate, "model")
        usage = _openai_usage(_attr_or_key(response, "usage"), self._rate)
        try:
            return _openai_payload(response, usage)
        except ProviderRejectedError:
            raise
        except Exception as exc:
            raise ProviderRejectedError("openai_invalid_response", usage) from exc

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
            provider_name="openai",
            invoke_provider=self._invoke,
            rate=self._rate,
            max_input_tokens=self.max_input_tokens,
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
    "OpenAISelectorAdapter",
    "compute_openai_usage_cost",
]
