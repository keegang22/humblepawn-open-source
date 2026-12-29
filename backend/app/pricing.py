"""Centralized model pricing registry, local token counting, and exact spend accounting."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Literal, TypedDict

ProviderName = Literal["gemini", "openai"]

RATES_VERIFIED_DATE = "2026-12-18"
DEFAULT_GEMINI_MODEL = "gemini-4-neon"
DEFAULT_OPENAI_MODEL = "gpt-6.2-sol"


class ModelPricingEntry(TypedDict):
    provider: ProviderName
    display_name: str
    rates_verified_date: str
    input_per_1m: float
    cached_input_per_1m: float
    output_per_1m: float
    long_context_threshold: int
    long_context_input_multiplier: float
    long_context_output_multiplier: float


# Post-Jan 2027 steady-state standard API rates (USD per 1M tokens).
MODEL_PRICING: dict[str, ModelPricingEntry] = {
    "gemini-3.5-flash-lite": {
        "provider": "gemini",
        "display_name": "Gemini 3.5 Flash-Lite",
        "rates_verified_date": RATES_VERIFIED_DATE,
        "input_per_1m": 0.30,
        "cached_input_per_1m": 0.03,
        "output_per_1m": 2.50,
        "long_context_threshold": 200_000,
        "long_context_input_multiplier": 1.0,
        "long_context_output_multiplier": 1.0,
    },
    "gemini-4-hydrogen": {
        "provider": "gemini",
        "display_name": "Gemini 4 Hydrogen",
        "rates_verified_date": RATES_VERIFIED_DATE,
        "input_per_1m": 1.50,
        "cached_input_per_1m": 0.075,
        "output_per_1m": 7.50,
        "long_context_threshold": 200_000,
        "long_context_input_multiplier": 1.0,
        "long_context_output_multiplier": 1.0,
    },
    "gemini-4-neon": {
        "provider": "gemini",
        "display_name": "Gemini 4 Neon",
        "rates_verified_date": RATES_VERIFIED_DATE,
        "input_per_1m": 3.00,
        "cached_input_per_1m": 0.15,
        "output_per_1m": 15.00,
        "long_context_threshold": 200_000,
        "long_context_input_multiplier": 1.0,
        "long_context_output_multiplier": 1.0,
    },
    "gemini-3.8-flash": {
        "provider": "gemini",
        "display_name": "Gemini 3.8 Flash",
        "rates_verified_date": RATES_VERIFIED_DATE,
        "input_per_1m": 1.50,
        "cached_input_per_1m": 0.15,
        "output_per_1m": 7.50,
        "long_context_threshold": 200_000,
        "long_context_input_multiplier": 1.0,
        "long_context_output_multiplier": 1.0,
    },
    "gpt-6-luna": {
        "provider": "openai",
        "display_name": "GPT-6 Luna",
        "rates_verified_date": RATES_VERIFIED_DATE,
        "input_per_1m": 0.10,
        "cached_input_per_1m": 0.01,
        "output_per_1m": 0.50,
        "long_context_threshold": 272_000,
        "long_context_input_multiplier": 2.0,
        "long_context_output_multiplier": 1.5,
    },
    "gpt-6.1-terra": {
        "provider": "openai",
        "display_name": "GPT-6.1 Terra",
        "rates_verified_date": RATES_VERIFIED_DATE,
        "input_per_1m": 1.00,
        "cached_input_per_1m": 0.05,
        "output_per_1m": 5.00,
        "long_context_threshold": 272_000,
        "long_context_input_multiplier": 2.0,
        "long_context_output_multiplier": 1.5,
    },
    "gpt-6.2-sol": {
        "provider": "openai",
        "display_name": "GPT-6.2 Sol",
        "rates_verified_date": RATES_VERIFIED_DATE,
        "input_per_1m": 2.00,
        "cached_input_per_1m": 0.10,
        "output_per_1m": 10.00,
        "long_context_threshold": 272_000,
        "long_context_input_multiplier": 2.0,
        "long_context_output_multiplier": 1.5,
    },
}

# Legacy tuple map preserved for existing router callers/tests.
MODEL_PRICING_USD_PER_1M: dict[str, tuple[float, float]] = {
    model_id: (entry["input_per_1m"], entry["output_per_1m"])
    for model_id, entry in MODEL_PRICING.items()
}


@dataclass(frozen=True, slots=True)
class TokenCostBreakdown:
    """Exact token & USD spend breakdown for a single provider API response."""

    exact_cost_usd: float
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    reasoning_or_thought_tokens: int
    provider: ProviderName
    model_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "exact_cost_usd": self.exact_cost_usd,
            "input_tokens": self.input_tokens,
            "cached_tokens": self.cached_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_or_thought_tokens": self.reasoning_or_thought_tokens,
            "provider": self.provider,
            "model_id": self.model_id,
        }


def _get_field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _get_int(obj: Any, name: str, *, required: bool = False) -> int:
    value = _get_field(obj, name)
    if value is None and not required and not (isinstance(obj, dict) and name in obj):
        return 0
    if type(value) is not int or not 0 <= value <= 2_147_483_647:
        raise ValueError(f"Invalid usage count: {name}")
    return value


def _detail(usage: Any, group: str, field: str) -> int:
    details = _get_field(usage, group)
    if details is None:
        if isinstance(usage, dict) and group in usage:
            raise ValueError(f"Invalid usage details: {group}")
        return _get_int(usage, field)
    count = _get_int(details, field, required=True)
    if _get_field(usage, field) is not None and _get_int(usage, field) != count:
        raise ValueError(f"Conflicting usage counts: {field}")
    return count


def resolve_pricing_entry(
    model_id: str,
    *,
    fallback_provider: ProviderName | None = None,
) -> ModelPricingEntry:
    """A response can be priced only with its own registered provider and model."""
    entry = MODEL_PRICING.get(model_id.strip().lower())
    if entry is None or (fallback_provider and entry["provider"] != fallback_provider):
        raise ValueError("No matching provider and model rate")
    return entry


def _compute_cost_from_counts(
    *,
    entry: ModelPricingEntry,
    input_tokens: int,
    cached_tokens: int,
    billable_output_tokens: int,
) -> float:
    if any(type(n) is not int or n < 0 for n in (input_tokens, cached_tokens, billable_output_tokens)):
        raise ValueError("Invalid token count")
    if cached_tokens > input_tokens:
        raise ValueError("Cached tokens exceed input")
    in_rate = Decimal(str(entry["input_per_1m"]))
    cached_rate = Decimal(str(entry["cached_input_per_1m"]))
    out_rate = Decimal(str(entry["output_per_1m"]))
    if input_tokens > entry["long_context_threshold"]:
        in_rate *= Decimal(str(entry["long_context_input_multiplier"]))
        cached_rate *= Decimal(str(entry["long_context_input_multiplier"]))
        out_rate *= Decimal(str(entry["long_context_output_multiplier"]))
    cost = (
        (input_tokens - cached_tokens) * in_rate
        + cached_tokens * cached_rate
        + billable_output_tokens * out_rate
    ) / 1_000_000
    return float(round(cost, 9))


def calculate_cost_usd(
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
) -> float:
    """Calculate USD cost using MODEL_PRICING given total input, billable output, and cached tokens."""
    entry = resolve_pricing_entry(model_name)
    return _compute_cost_from_counts(
        entry=entry,
        input_tokens=input_tokens,
        cached_tokens=cached_tokens,
        billable_output_tokens=output_tokens,
    )


def calculate_gemini_cost(
    usage_metadata: Any, model_id: str, *, response_date: date | None = None,
    require_output: bool = False,
) -> TokenCostBreakdown:
    """Calculate exact USD spend from Gemini `usage_metadata` or Interactions `usage`.

    - Bills `thoughts_token_count` / `total_thought_tokens` at `output_per_1m`.
    - Subtracts `cached_content_token_count` / `total_cached_tokens` from input tokens.
    """
    entry = resolve_pricing_entry(model_id, fallback_provider="gemini")
    billed_on = response_date or datetime.now(timezone.utc).date()
    # https://aistudio.google.com/docs/pricing#gemini-3-8-flash
    if model_id == "gemini-3.8-flash" and billed_on < date(2027, 1, 1):
        entry = {**entry, "input_per_1m": 0.75, "output_per_1m": 3.75, "cached_input_per_1m": 0.075}
    interactions = _get_field(usage_metadata, "total_input_tokens") is not None
    if interactions == (_get_field(usage_metadata, "prompt_token_count") is not None):
        raise ValueError("Missing or ambiguous Gemini usage")
    if interactions:
        if _get_int(usage_metadata, "total_tool_use_tokens"):
            raise ValueError("Unexpected tool usage")
        input_tokens = _get_int(usage_metadata, "total_input_tokens", required=True)
        raw_output = _get_int(usage_metadata, "total_output_tokens", required=True)
        thought_tokens = _get_int(usage_metadata, "total_thought_tokens")
        cached_tokens = _get_int(usage_metadata, "total_cached_tokens")
        total = _get_int(usage_metadata, "total_tokens")
        # Interactions totals disambiguate whether thoughts are already in output.
        included = total == input_tokens + raw_output
        billable_output = raw_output if included else raw_output + thought_tokens
        total_field = "total_tokens"
    else:
        input_tokens = _get_int(usage_metadata, "prompt_token_count", required=True)
        cached_tokens = _get_int(usage_metadata, "cached_content_token_count")
        thought_tokens = _get_int(usage_metadata, "thoughts_token_count")
        # The calculator also supports a cached input-only price quote.
        raw_output = _get_int(
            usage_metadata, "candidates_token_count",
            required=require_output or cached_tokens != input_tokens or bool(thought_tokens),
        )
        billable_output = raw_output + thought_tokens
        total_field = "total_token_count"
        total = _get_int(usage_metadata, total_field)
    if not input_tokens or not thought_tokens <= billable_output <= 2_147_483_647:
        raise ValueError("Inconsistent Gemini usage")
    if _get_field(usage_metadata, total_field) is not None and total != input_tokens + billable_output:
        raise ValueError("Inconsistent Gemini total")

    exact_cost = _compute_cost_from_counts(
        entry=entry,
        input_tokens=input_tokens,
        cached_tokens=cached_tokens,
        billable_output_tokens=billable_output,
    )
    return TokenCostBreakdown(
        exact_cost_usd=exact_cost,
        input_tokens=input_tokens,
        cached_tokens=cached_tokens,
        output_tokens=billable_output,
        reasoning_or_thought_tokens=thought_tokens,
        provider="gemini",
        model_id=model_id,
    )


def calculate_openai_cost(usage: Any, model_id: str) -> TokenCostBreakdown:
    """Calculate exact USD spend from OpenAI Responses API or ChatCompletions `usage`.

    - Bills `output_tokens` (which already includes `reasoning_tokens`) at `output_per_1m`.
    - Subtracts `cached_tokens` from `input_tokens`.
    """
    entry = resolve_pricing_entry(model_id, fallback_provider="openai")
    responses = _get_field(usage, "input_tokens") is not None
    if responses == (_get_field(usage, "prompt_tokens") is not None):
        raise ValueError("Missing or ambiguous OpenAI usage")
    source, target = ("input_tokens", "output_tokens") if responses else (
        "prompt_tokens", "completion_tokens"
    )
    input_tokens = _get_int(usage, source, required=True)
    billable_output = _get_int(usage, target, required=True)
    cached_tokens = _detail(usage, source + "_details", "cached_tokens")
    reasoning_tokens = _detail(usage, target + "_details", "reasoning_tokens")
    if not input_tokens or reasoning_tokens > billable_output:
        raise ValueError("Inconsistent OpenAI usage")
    total = _get_int(usage, "total_tokens")
    if _get_field(usage, "total_tokens") is not None and total != input_tokens + billable_output:
        raise ValueError("Inconsistent OpenAI total")
    exact_cost = _compute_cost_from_counts(
        entry=entry,
        input_tokens=input_tokens,
        cached_tokens=cached_tokens,
        billable_output_tokens=billable_output,
    )
    return TokenCostBreakdown(
        exact_cost_usd=exact_cost,
        input_tokens=input_tokens,
        cached_tokens=cached_tokens,
        output_tokens=billable_output,
        reasoning_or_thought_tokens=reasoning_tokens,
        provider="openai",
        model_id=model_id,
    )


REASONING_MODELS: frozenset[str] = frozenset(
    {
        "gemini-4-neon",
        "gemini-4-hydrogen",
        "gpt-6.2-sol",
        "gpt-6.1-terra",
    }
)


def is_reasoning_model(model_id: str) -> bool:
    """Return True if the model emits hidden reasoning/thinking tokens billed as output."""
    return model_id.strip().lower() in REASONING_MODELS


def estimate_moment_cost_range(
    *,
    model_id: str,
    provider: ProviderName,
    input_tokens_per_moment: int,
    ema_output_tokens: float,
    total_moments: int,
) -> tuple[int, int, float, float]:
    """Compute (min_out_tokens, max_out_tokens, min_cost_usd, max_cost_usd) for a batch."""
    min_out = max(1, round(0.80 * ema_output_tokens))
    upper_mult = 1.65 if is_reasoning_model(model_id) else 1.35
    max_out = max(min_out, round(upper_mult * ema_output_tokens))
    if total_moments <= 0:
        return min_out, max_out, 0.0, 0.0
    per_min = calculate_cost_usd(model_id, input_tokens_per_moment, min_out)
    per_max = calculate_cost_usd(model_id, input_tokens_per_moment, max_out)
    return min_out, max_out, round(total_moments * per_min, 4), round(total_moments * per_max, 4)


class TokenCountUnavailable(RuntimeError):
    """An input estimate cannot be produced without a tokenizer."""


@lru_cache(maxsize=16)
def _local_encoding(provider: ProviderName, model_id: str) -> tuple[Any, str]:
    if provider == "openai":
        import tiktoken

        try:
            return tiktoken.encoding_for_model(model_id), f"{model_id} tokenizer"
        except KeyError:
            return tiktoken.get_encoding("o200k_base"), "o200k_base proxy"

    from google.genai import local_tokenizer

    try:
        return local_tokenizer.LocalTokenizer(model_name=model_id), f"{model_id} tokenizer"
    except ValueError:
        return local_tokenizer.LocalTokenizer(model_name="gemini-2.5-flash"), "Gemini 2.5 Flash proxy"


def estimate_prompt_tokens(text: str, provider: ProviderName, model_id: str) -> tuple[int, str]:
    """Count a representative text prompt locally and disclose any substitute encoding."""
    try:
        tokenizer, method = _local_encoding(provider, model_id)
        if provider == "openai":
            return len(tokenizer.encode(text, disallowed_special=())), method
        return int(tokenizer.count_tokens(text).total_tokens), method
    except Exception as exc:
        raise TokenCountUnavailable("The local token counter is unavailable.") from exc


def count_local_input_tokens(
    text: str, *, provider: ProviderName = "gemini", model_id: str | None = None,
    genai_client: Any | None = None,
) -> int:
    """Use only the local text tokenizer. An optional client never receives the prompt."""
    model = model_id or (DEFAULT_GEMINI_MODEL if provider == "gemini" else DEFAULT_OPENAI_MODEL)
    return estimate_prompt_tokens(text, provider, model)[0] if text else 0
