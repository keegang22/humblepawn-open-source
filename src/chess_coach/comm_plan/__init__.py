"""23. Preverified communication-plan builder and strict LLM selector adapters (REQ-027, REQ-028)."""

from chess_coach.comm_plan.deterministic_adapter import (
    APPROVED_DETAIL_LEVELS,
    APPROVED_STYLE_IDS,
    VERBATIM_SELECTOR_SYSTEM_PROMPT,
    PlanSelectionBinding,
    PlanSelectionOutput,
    ProviderRejectedError,
    ProviderTransientError,
    SelectionOutcome,
    SpendCircuitBreaker,
    UsageAccounting,
    build_candidate_plans,
    build_canonical_selection_schema,
    build_sanitized_selector_input,
    run_selector_with_guardrails,
    sanitize_text_for_llm,
    select_plan_deterministic,
    validate_selection_against_binding,
)
from chess_coach.comm_plan.gemini_adapter import (
    GeminiSelectorAdapter,
    compute_gemini_usage_cost,
    transform_schema_for_gemini,
)
from chess_coach.comm_plan.openai_adapter import (
    OpenAISelectorAdapter,
    compute_openai_usage_cost,
)

__all__ = [
    "APPROVED_DETAIL_LEVELS",
    "APPROVED_STYLE_IDS",
    "GeminiSelectorAdapter",
    "OpenAISelectorAdapter",
    "PlanSelectionBinding",
    "PlanSelectionOutput",
    "ProviderRejectedError",
    "ProviderTransientError",
    "SelectionOutcome",
    "SpendCircuitBreaker",
    "UsageAccounting",
    "VERBATIM_SELECTOR_SYSTEM_PROMPT",
    "build_candidate_plans",
    "build_canonical_selection_schema",
    "build_sanitized_selector_input",
    "compute_gemini_usage_cost",
    "compute_openai_usage_cost",
    "run_selector_with_guardrails",
    "sanitize_text_for_llm",
    "select_plan_deterministic",
    "transform_schema_for_gemini",
    "validate_selection_against_binding",
]
