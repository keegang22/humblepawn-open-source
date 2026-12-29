"""Explicit runtime opt-in for the engine's prepaid communication selectors."""

import os
from dataclasses import dataclass

from .accounting import SpendCircuitBreaker
from .deterministic_adapter import select_plan_deterministic
from .gemini_adapter import GeminiSelectorAdapter
from .openai_adapter import OpenAISelectorAdapter
from .tokenizers import TokenizerUnavailable, offline_token_counter


@dataclass(frozen=True)
class ProviderSelection:
    adapters: dict[str, OpenAISelectorAdapter | GeminiSelectorAdapter]
    breaker: SpendCircuitBreaker

    @classmethod
    def configured(cls, config):
        breaker = SpendCircuitBreaker(
            enabled=config.enabled, per_request_cap_usd=config.per_request_usd,
            daily_cap_usd=config.daily_usd, monthly_cap_usd=config.monthly_usd,
        )
        adapters = {}
        if config.enabled and config.daily_usd and config.monthly_usd and config.per_request_usd:
            for name, factory, variables in (
                ("openai", OpenAISelectorAdapter, ("OPENAI_API_KEY",)),
                ("gemini", GeminiSelectorAdapter, ("GEMINI_API_KEY", "GOOGLE_API_KEY")),
            ):
                if name not in config.allowed:
                    continue
                key = next((value for var in variables if (value := os.environ.get(var))), None)
                if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
                    continue
                adapters[name] = factory(
                    api_key=key, max_output_tokens=config.max_output_tokens, timeout_seconds=config.timeout_seconds,
                )
        return cls(adapters, breaker)

    def available(self, provider: str) -> bool:
        adapter = self.adapters.get(provider)
        if adapter is None:
            return False
        try:
            offline_token_counter(provider, adapter.model)
        except (TokenizerUnavailable, ImportError):
            return False
        return True

    def select(self, provider, plans, binding, *, learner_tier="intermediate"):
        if provider == "deterministic":
            return select_plan_deterministic(plans)
        adapter = self.adapters.get(provider)
        if adapter is None:
            reason = "PROVIDER_DISABLED" if not self.breaker.enabled else "PROVIDER_NOT_CONFIGURED"
            if provider not in ("openai", "gemini"):
                reason = "PROVIDER_NOT_ALLOWED"
            return select_plan_deterministic(plans, fallback_triggered=True, fallback_reason=reason)
        return adapter.select_plan(candidate_plans=plans, binding=binding, breaker=self.breaker, learner_tier=learner_tier)
