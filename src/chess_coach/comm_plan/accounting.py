"""Versioned selector pricing, strict usage decoding and atomic spend reservations."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Literal
from uuid import uuid4

from chess_coach.config import Price, Providers
from chess_coach.contracts.audit import ProviderAttemptAudit

Provider = Literal["openai", "gemini"]
ZERO = Decimal(0)
MILLION = Decimal(1_000_000)
_MISSING = object()


def usd(value: float | Decimal) -> Decimal:
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("USD amount must be finite and nonnegative")
    return amount


@dataclass(frozen=True)
class RateBinding:
    provider: Provider
    model: str
    version: str
    source: str
    input: Decimal
    cached: Decimal
    output: Decimal

    def price(self, inputs: int, cached: int, billable_output: int) -> Decimal:
        return ((inputs - cached) * self.input + cached * self.cached
                + billable_output * self.output) / MILLION


def bind_rate(
    settings: Providers, provider: Provider, model: str | None = None, rate: Price | None = None,
) -> RateBinding:
    canonical = settings.usd_per_million[provider]
    if model is not None and model != canonical.model:
        raise ValueError("Unknown selector model for provider")
    if rate is not None and rate != canonical:
        raise ValueError("Selector rate does not match the versioned provider table")
    return RateBinding(
        provider, canonical.model, settings.pricing_date.isoformat(), str(canonical.source),
        usd(canonical.input), usd(canonical.cached_input), usd(canonical.output),
    )


@dataclass(frozen=True)
class Attempt:
    request_id: str
    number: int
    started_at: datetime
    rate: RateBinding
    reserved_usd: Decimal


@dataclass(frozen=True)
class Charge:
    attempt: Attempt
    finished_at: datetime
    status: str
    usage: UsageAccounting | None = None
    rejection_reason: str | None = None
    token_cap_exceeded: bool = False
    cost_cap_exceeded: bool = False


@dataclass(frozen=True)
class UsageAccounting:
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    exact_usd: Decimal | None = ZERO
    rate: RateBinding | None = None
    billable_output_tokens: int = 0
    attempts: tuple[Charge, ...] = ()

    @property
    def cost_usd(self) -> float | None:
        return None if self.exact_usd is None else float(self.exact_usd)

    @property
    def known_usd(self) -> Decimal:
        if self.attempts:
            return sum((r.usage.exact_usd for r in self.attempts
                        if r.usage is not None and r.usage.exact_usd is not None), ZERO)
        return self.exact_usd if self.exact_usd is not None else ZERO

    def audit_attempts(self) -> tuple[ProviderAttemptAudit, ...]:
        return tuple(
            ProviderAttemptAudit(
                provider=entry.attempt.rate.provider, model=entry.attempt.rate.model,
                rate_version=entry.attempt.rate.version, outcome=entry.status,
                rejection_reason=entry.rejection_reason,
                token_cap_exceeded=entry.token_cap_exceeded, cost_cap_exceeded=entry.cost_cap_exceeded,
                input_tokens=entry.usage.input_tokens if entry.usage else None,
                cached_tokens=entry.usage.cached_tokens if entry.usage else None,
                output_tokens=entry.usage.output_tokens if entry.usage else None,
                reasoning_tokens=entry.usage.reasoning_tokens if entry.usage else None,
                billable_output_tokens=entry.usage.billable_output_tokens if entry.usage else None,
                cost_usd=entry.usage.exact_usd if entry.usage else None,
            )
            for entry in self.attempts
        )

    def matches(self, rate: RateBinding) -> bool:
        counts = (
            self.input_tokens, self.cached_tokens, self.output_tokens,
            self.reasoning_tokens, self.billable_output_tokens,
        )
        return (
            self.rate == rate
            and all(type(value) is int and value >= 0 for value in counts)
            and 0 <= self.cached_tokens <= self.input_tokens and self.input_tokens > 0
            and self.reasoning_tokens <= self.billable_output_tokens
            and self.billable_output_tokens == (
                self.output_tokens + (self.reasoning_tokens if rate.provider == "gemini" else 0)
            )
            and self.exact_usd == rate.price(
                self.input_tokens, self.cached_tokens, self.billable_output_tokens,
            )
        )

    @classmethod
    def from_attempts(cls, records: list[Charge]) -> UsageAccounting:
        known = [record.usage for record in records if record.usage is not None]
        unknown = any(record.status == "USAGE_UNKNOWN" for record in records)
        return cls(
            input_tokens=sum(u.input_tokens for u in known),
            cached_tokens=sum(u.cached_tokens for u in known),
            output_tokens=sum(u.output_tokens for u in known),
            reasoning_tokens=sum(u.reasoning_tokens for u in known),
            exact_usd=None if unknown else sum((u.known_usd for u in known), ZERO),
            billable_output_tokens=sum(u.billable_output_tokens for u in known),
            attempts=tuple(records),
        )


class UsageUnavailable(ValueError):
    """The response cannot be priced against the bound model and rate."""


def field(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)


def count(obj: Any, name: str, *, optional: bool = False) -> int:
    value = field(obj, name, _MISSING)
    if optional and (value is _MISSING or (value is None and not isinstance(obj, Mapping))):
        return 0
    if type(value) is not int or not 0 <= value <= 2_147_483_647:
        raise UsageUnavailable("Invalid or missing usage count: " + name)
    return value


def priced_usage(
    rate: RateBinding, inputs: int, cached: int, output: int, reasoning: int, billable: int,
) -> UsageAccounting:
    if inputs <= 0 or cached > inputs or reasoning > billable or output > billable:
        raise UsageUnavailable("Inconsistent provider usage")
    return UsageAccounting(
        inputs, cached, output, reasoning, rate.price(inputs, cached, billable), rate, billable,
    )


def validate_response_model(response: Any, rate: RateBinding, model_field: str) -> None:
    model = field(response, model_field)
    if model is not None and model != rate.model:
        raise UsageUnavailable("Response model does not match the selector rate")


class SpendCircuitBreaker:
    """Atomic admission and settlement within one shared process-local ledger."""

    def __init__(
        self, *, enabled: bool = False, per_request_cap_usd: float | Decimal = 0.05,
        daily_cap_usd: float | Decimal = 0.0, monthly_cap_usd: float | Decimal = 0.0,
        run_cap_usd: Decimal | None = None,
    ) -> None:
        self.enabled = enabled
        self._request_cap = usd(per_request_cap_usd)
        self._daily_cap = usd(daily_cap_usd)
        self._monthly_cap = usd(monthly_cap_usd)
        self._lock = threading.Lock()
        self._holds: dict[tuple[str, int], Attempt] = {}
        self._daily: dict[date, Decimal] = {}
        self._monthly: dict[tuple[int, int], Decimal] = {}
        self._blocked = False
        self._run_cap = usd(run_cap_usd) if run_cap_usd is not None else None
        self._run_spent = ZERO

    @property
    def per_request_cap_usd(self) -> float:
        return float(self._request_cap)

    def _check(
        self, now: datetime, estimate: Decimal, prior: Decimal,
    ) -> tuple[bool, str | None]:
        if not self.enabled:
            return False, "PROVIDER_DISABLED"
        if self._blocked:
            return False, "SPEND_RECONCILIATION_REQUIRED"
        if not self._daily_cap or not self._monthly_cap:
            return False, "ZERO_SPEND_CAP"
        if prior + estimate > self._request_cap:
            return False, "PER_REQUEST_CAP_EXCEEDED"
        held = sum((a.reserved_usd for a in self._holds.values()), ZERO)
        if self._run_cap is not None and self._run_spent + held + estimate > self._run_cap:
            return False, "RUN_CAP_EXCEEDED"
        if self._daily.get(now.date(), ZERO) + held + estimate > self._daily_cap:
            return False, "DAILY_CAP_EXCEEDED"
        if self._monthly.get((now.year, now.month), ZERO) + held + estimate > self._monthly_cap:
            return False, "MONTHLY_CAP_EXCEEDED"
        return True, None

    def can_spend(self, estimated_usd: float = 0.001) -> tuple[bool, str | None]:
        with self._lock:
            return self._check(datetime.now(timezone.utc), usd(estimated_usd), ZERO)

    def reserve(
        self, request_id: str, number: int, rate: RateBinding, estimate: Decimal, prior: Decimal,
    ) -> tuple[Attempt | None, str | None]:
        with self._lock:
            now = datetime.now(timezone.utc)
            ok, reason = self._check(now, usd(estimate), usd(prior))
            if not ok:
                return None, reason
            key = request_id, number
            if key in self._holds:
                raise ValueError("Duplicate selector reservation")
            attempt = Attempt(request_id, number, now, rate, estimate)
            self._holds[key] = attempt
            return attempt, None

    def _charge(self, now: datetime, amount: Decimal) -> None:
        self._run_spent += amount
        day, month = now.date(), (now.year, now.month)
        self._daily[day] = self._daily.get(day, ZERO) + amount
        self._monthly[month] = self._monthly.get(month, ZERO) + amount

    def settle(
        self, attempt: Attempt, usage: UsageAccounting | None, *,
        rate_limited: bool = False, over_token_limit: bool = False,
    ) -> Charge:
        with self._lock:
            key = attempt.request_id, attempt.number
            if self._holds.get(key) is not attempt:
                raise ValueError("Invalid selector reservation")
            del self._holds[key]
            now = datetime.now(timezone.utc)
            if rate_limited and usage is None:
                return Charge(attempt, now, "RATE_LIMITED")
            if usage is None or not usage.matches(attempt.rate) or usage.exact_usd is None:
                self._blocked = True
                return Charge(attempt, now, "USAGE_UNKNOWN")
            # Preserve the full bill before deciding whether the plan may be used.
            amount = usage.exact_usd
            ok, _ = self._check(now, amount, ZERO)
            cost_overrun = amount > attempt.reserved_usd or not ok
            overrun = cost_overrun or over_token_limit
            self._charge(now, amount)
            if overrun:
                self._blocked = True
            return Charge(
                attempt, now, "OVERRUN" if overrun else "ACCOUNTED", usage,
                token_cap_exceeded=over_token_limit, cost_cap_exceeded=cost_overrun,
            )

    def record_spend(self, actual_usd: float) -> None:
        with self._lock:
            self._charge(datetime.now(timezone.utc), usd(actual_usd))

    @property
    def daily_spent_usd(self) -> float:
        with self._lock:
            return float(self._daily.get(datetime.now(timezone.utc).date(), ZERO))

    @property
    def monthly_spent_usd(self) -> float:
        with self._lock:
            now = datetime.now(timezone.utc)
            return float(self._monthly.get((now.year, now.month), ZERO))


def request_id() -> str:
    return uuid4().hex
