"""Stateless Gemini and OpenAI API adapters with response-level usage accounting."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from google import genai

from backend.app.schemas import CoachingLLMOutput
from backend.app.services.spend import MAX_OUTPUT_TOKENS


def transport_reason(exc: Exception) -> str:
    """Keep only the exception type and numeric HTTP status, never SDK error text."""
    name = type(exc).__name__
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name) or name.startswith("AIza"):
        name = "ProviderError"
    reason = f"api_error:{name}"
    error: BaseException | None = exc
    # Some SDKs wrap an HTTP error in a connection or response parsing error.
    for _ in range(5):
        if error is None:
            break
        for status in (
            getattr(error, "status_code", None),
            getattr(getattr(error, "response", None), "status_code", None),
            getattr(error, "code", None),
        ):
            if type(status) is int and 100 <= status <= 599:
                return f"{reason}:http_{status}"
        error = error.__cause__ or error.__context__
    return reason


def log_transport_failure(exc: Exception) -> str:
    reason = transport_reason(exc)
    logging.getLogger(__name__).warning("Provider transport failure %s", reason)
    return reason


def create_gemini_client(api_key: str) -> genai.Client:
    """Leave retries to the coach so every request has its own spend reservation."""
    return genai.Client(
        api_key=api_key,
        http_options=genai.types.HttpOptions(
            retry_options=genai.types.HttpRetryOptions(attempts=1),
        ),
    )


def request_bytes(system: str, prompt: str, schema: dict[str, Any]) -> int:
    return len(json.dumps([system, prompt, schema], ensure_ascii=False).encode("utf-8"))


def response_usage(response: Any) -> Any:
    usage = getattr(response, "usage", None)
    return usage if usage is not None else getattr(response, "usage_metadata", None)


def _strict_openai_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Recursively enforce additionalProperties=false on object nodes for OpenAI strict JSON."""
    cloned = dict(schema)
    if cloned.get("type") == "object" or "properties" in cloned:
        cloned.setdefault("additionalProperties", False)
    if "properties" in cloned and isinstance(cloned["properties"], dict):
        cloned["properties"] = {
            k: _strict_openai_json_schema(v) if isinstance(v, dict) else v
            for k, v in cloned["properties"].items()
        }
    if "items" in cloned and isinstance(cloned["items"], dict):
        cloned["items"] = _strict_openai_json_schema(cloned["items"])
    if "$defs" in cloned and isinstance(cloned["$defs"], dict):
        cloned["$defs"] = {
            k: _strict_openai_json_schema(v) if isinstance(v, dict) else v
            for k, v in cloned["$defs"].items()
        }
    return cloned


def _call_gemini_structured(
    *,
    client: Any,
    model_name: str,
    thinking_level: str,
    system_instruction: str,
    prompt: str,
    timeout_seconds: float,
) -> Any:
    """Execute one stateless single-pass Gemini Interactions API call with structured JSON output."""
    return client.interactions.create(
        model=model_name,
        system_instruction=system_instruction,
        input=prompt,
        generation_config={"thinking_level": thinking_level, "max_output_tokens": MAX_OUTPUT_TOKENS},
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": CoachingLLMOutput.model_json_schema(),
        },
        store=False,
        automatic_continuation=False,
        timeout=timeout_seconds,
    )


def _extract_openai_output_text(response: Any) -> str | None:
    direct = getattr(response, "output_text", None)
    if isinstance(direct, str) and direct.strip():
        return direct
    output_items = getattr(response, "output", None)
    if isinstance(output_items, list):
        for item in output_items:
            content_list = getattr(item, "content", None)
            if isinstance(content_list, list):
                for part in content_list:
                    txt = getattr(part, "text", None)
                    if isinstance(txt, str) and txt.strip():
                        return txt
    choices = getattr(response, "choices", None)
    if isinstance(choices, list) and choices:
        msg = getattr(choices[0], "message", None)
        content = getattr(msg, "content", None)
        if isinstance(content, str) and content.strip():
            return content
    return None


def _call_openai_structured(
    *,
    client: Any,
    model_name: str,
    system_instruction: str,
    prompt: str,
    timeout_seconds: float,
) -> Any:
    """Execute one stateless OpenAI Responses API call with strict JSON schema output."""
    strict_schema = _strict_openai_json_schema(CoachingLLMOutput.model_json_schema())
    return client.responses.create(
        max_output_tokens=MAX_OUTPUT_TOKENS,
        model=model_name,
        instructions=system_instruction,
        input=prompt,
        text={
            "format": {
                "type": "json_schema",
                "name": "coaching_explanation",
                "strict": True,
                "schema": strict_schema,
            }
        },
        store=False,
        timeout=timeout_seconds,
    )


def call_gemini_text(
    client: Any, model_name: str, system_instruction: str, prompt: str,
    max_output_tokens: int, timeout_seconds: float,
) -> Any:
    """One stateless plain-text Interactions call for coach voice."""
    return client.interactions.create(
        model=model_name,
        system_instruction=system_instruction,
        input=prompt,
        generation_config={
            "thinking_level": "minimal" if "flash-lite" in model_name else "low",
            "max_output_tokens": max_output_tokens,
        },
        store=False,
        automatic_continuation=False,
        timeout=timeout_seconds,
    )


def call_openai_text(
    client: Any, model_name: str, system_instruction: str, prompt: str,
    max_output_tokens: int, timeout_seconds: float,
) -> Any:
    """One stateless plain-text Responses call for coach voice."""
    return client.responses.create(
        model=model_name,
        instructions=system_instruction,
        input=prompt,
        max_output_tokens=max_output_tokens,
        store=False,
        timeout=timeout_seconds,
    )
