"""Run the live selector against the matched, independently audited Stage G baseline."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import partial
from pathlib import Path
from uuid import uuid4

from chess_coach.api.redaction import install_redaction
from chess_coach.comm_plan.accounting import SpendCircuitBreaker, usd
from chess_coach.comm_plan.gemini_adapter import GeminiSelectorAdapter
from chess_coach.comm_plan.openai_adapter import OpenAISelectorAdapter
from chess_coach.comm_plan.tokenizers import offline_token_counter
from chess_coach.config import ROOT, load_settings
from chess_coach.contracts.audit import AnalysisAuditLog, PublicationAudit
from chess_coach.contracts.chess_domain import identity_digest
from chess_coach.eval_bench import run_benchmark_suite
from chess_coach.eval_bench.ablation import BudgetExceeded, DEADLINE_MS, STAGE_I_FEATURE, STAGE_I_PROTOCOL, seal_selection


class StageHStopped(RuntimeError):
    """Stop scheduling paid calls when further spend cannot be authorized."""


def _adapter_factory(provider):
    adapter, variables = {
        "openai": (OpenAISelectorAdapter, ("OPENAI_API_KEY",)),
        "gemini": (GeminiSelectorAdapter, ("GEMINI_API_KEY", "GOOGLE_API_KEY")),
    }[provider]
    key = next((value for name in variables if (value := os.getenv(name))), "")
    if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise ValueError("selected provider API key is unavailable")
    settings = load_settings().providers
    offline_token_counter(provider, settings.usd_per_million[provider].model)
    return partial(adapter, api_key=key, max_output_tokens=settings.max_output_tokens, authorize_live_spend=True)


class MatchedStageH:
    def __init__(self, provider, cap, node_cap, adapter_factory, *, enable_stage_i=False):
        self.provider = provider
        self.cap = cap
        self.node_cap = node_cap
        self.adapter_factory = adapter_factory
        self.breaker = SpendCircuitBreaker(
            enabled=True, per_request_cap_usd=cap, daily_cap_usd=cap, monthly_cap_usd=cap, run_cap_usd=cap,
        )
        self.audits: list[AnalysisAuditLog] = []
        self.pairs: list[dict] = []
        self.enable_stage_i = enable_stage_i
        self.experimental_pairs: list[dict] = []

    def __call__(self, row, history, binding, claims, plans, baseline):
        remaining_ms = DEADLINE_MS - row.cumulative_ms
        if remaining_ms < 1:
            return
        start = (time.perf_counter(), time.process_time())
        adapter = self.adapter_factory(timeout_seconds=remaining_ms / 1000)
        outcome = adapter.select_plan(candidate_plans=plans, binding=binding, breaker=self.breaker, max_retries=0)
        usage = outcome.usage
        reason = outcome.fallback_reason
        plan = outcome.selected_plan
        selected_passed = False
        published_provider = "deterministic"
        delivered = False
        if outcome.provider == self.provider:
            sealed = seal_selection(history, binding.evidence_set_hash, claims, outcome)
            selected_passed = sealed.verification_result.passed and bool(sealed.clause_traces)
            if selected_passed:
                try:
                    row.record("H", start, accepted=True, clauses=len(sealed.clause_traces),
                               plan_changed=plan.plan_id != baseline.selected_plan.plan_id)
                except BudgetExceeded:
                    reason = "MATCHED_DEADLINE_EXCEEDED"
                else:
                    delivered = True
                    published_provider = self.provider
            else:
                reason = "CLAUSE_AUDIT_REJECTED"
        attempted_plan = plan
        if not delivered:
            plan = baseline.selected_plan

        self.audits.append(AnalysisAuditLog(
            audit_id=uuid4().hex, request_id=uuid4().hex, timestamp_utc=datetime.now(timezone.utc),
            dependency_fingerprint=binding.evidence_set_hash, engine_versions={},
            artifact_digests={}, profile_name="stage_h", nodes_spent=row.nodes, maia_batches=0,
            llm_tokens_in=usage.input_tokens, llm_tokens_cached=usage.cached_tokens, llm_tokens_out=usage.output_tokens,
            llm_tokens_reasoning=usage.reasoning_tokens, llm_cost_usd=float(usage.known_usd),
            latency_ms=(time.perf_counter() - start[0]) * 1000,
            verification_failures=int(reason == "CLAUSE_AUDIT_REJECTED"), abstentions=int(not delivered),
            degradations=(reason,) if reason else (),
            publication=PublicationAudit(
                evidence_digest=binding.evidence_set_hash, plan_digest=identity_digest(plan.model_dump(mode="json")),
                attempted_plan_digest=identity_digest(attempted_plan.model_dump(mode="json")),
                approved_claim_ids=plan.ordered_claim_ids, requested_provider=self.provider,
                published_provider=published_provider, provider_attempts=usage.audit_attempts(),
                known_cost_usd=usage.known_usd, total_cost_usd=usage.exact_usd,
                selected_clause_audit_passed=selected_passed, final_clause_audit_passed=True, fallback_reason=reason,
            ),
        ))
        adapter.close()
        if usage.attempts:
            baseline_ms = row.stages["G"]["elapsed_ms"]
            assisted_ms = row.stages["H"]["elapsed_ms"] if delivered else None
            self.pairs.append({
                "decision_id": row.fixture, "audit_id": self.audits[-1].audit_id,
                "nodes": row.nodes, "g_ms": baseline_ms, "h_ms": assisted_ms,
                "attempt_ms": self.audits[-1].latency_ms,
                "delta_ms": assisted_ms - baseline_ms if assisted_ms is not None else None,
                "g_level": row.stages["G"]["level"],
                "selected_detail_level": outcome.selected_detail_level if delivered else None,
                "selected_style_id": outcome.selected_style_id if delivered else None,
                "delivered": delivered, "fallback_reason": reason,
            })
        if any(attempt.status in {"OVERRUN", "USAGE_UNKNOWN"} for attempt in usage.attempts):
            raise StageHStopped(reason or "SPEND_RECONCILIATION_REQUIRED")
        if reason in {"RUN_CAP_EXCEEDED", "PER_REQUEST_CAP_EXCEEDED",
                      "DAILY_CAP_EXCEEDED", "MONTHLY_CAP_EXCEEDED", "SPEND_RECONCILIATION_REQUIRED"}:
            raise StageHStopped(reason)

    def record_experimental(self, row):
        experimental = row.stages.get("I")
        self.experimental_pairs.append({
            "decision_id": row.fixture, "nodes": row.nodes, "h_ms": row.stages["H"]["elapsed_ms"],
            "i_ms": experimental["elapsed_ms"] if experimental else None, "delivered": experimental is not None,
            "abstention": row.abstention if experimental is None else None,
            "resource_cost": row.evidence.get("stage_i_resource_cost"),
        })

    def experimental_receipt(self, input_sha256):
        return {"stage": "I", "mode": "EXPERIMENTAL", "split": "held_out", "feature": STAGE_I_FEATURE,
                "protocol": STAGE_I_PROTOCOL, "deadline_ms": DEADLINE_MS, "node_cap_per_decision": self.node_cap,
                "input_sha256": input_sha256, "paired_decisions": self.experimental_pairs}

    def receipt(self, stopped, input_sha256):
        delivered = sum(pair["delivered"] for pair in self.pairs)
        audits = [entry.model_dump(mode="json") for entry in self.audits]
        known = sum((entry.publication.known_cost_usd for entry in self.audits), Decimal(0))
        uncertain = any(entry.publication.total_cost_usd is None for entry in self.audits)
        return {
            "stage": "H", "mode": "LLM_ASSISTED_PLANNING" if delivered and not stopped else "INCOMPLETE",
            "provider": self.provider, "max_cost_usd": str(self.cap), "known_cost_usd": str(known),
            "total_cost_usd": None if uncertain else str(known), "max_retries": 0, "split": "held_out",
            "deadline_ms": DEADLINE_MS, "node_cap_per_decision": self.node_cap, "input_sha256": input_sha256,
            "provider_calls": sum(len(entry["publication"]["provider_attempts"]) for entry in audits),
            "paired_decisions": self.pairs, "delivered": delivered, "stop_reason": stopped, "audit_logs": audits,
        }


def _parse_cost(raw):
    try:
        return usd(Decimal(raw))
    except (InvalidOperation, ValueError) as exc:
        raise argparse.ArgumentTypeError("expected a finite nonnegative USD amount") from exc


def main(argv):
    parser = argparse.ArgumentParser(prog="python -m chess_coach.eval_bench stage-h")
    parser.add_argument("--authorize-live-spend", action="store_true")
    parser.add_argument("--max-cost-usd", type=_parse_cost, default=Decimal("0.01"))
    parser.add_argument("--provider", required=True, choices=("openai", "gemini"))
    parser.add_argument("--sf-nodes", type=int, default=12_000)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/m8b_stage_h.json")
    parser.add_argument("--stage-i-output", type=Path)
    args = parser.parse_args(argv)
    if not args.authorize_live_spend:
        parser.error("--authorize-live-spend is required before any provider can be used")
    install_redaction()
    try:
        cap = usd(args.max_cost_usd)
        if not cap or args.sf_nodes <= 0:
            raise ValueError("positive finite spend and Stockfish node caps are required")
        if args.stage_i_output and (args.stage_i_output.exists() or args.stage_i_output.resolve() == args.output.resolve()):
            raise FileExistsError("Stage I requires a fresh output path distinct from the Stage H receipt")
        runner = MatchedStageH(args.provider, cap, args.sf_nodes * 4, _adapter_factory(args.provider),
                               enable_stage_i=args.stage_i_output is not None)
        with args.output.open("x", encoding="utf-8") as output:
            input_sha256 = {}
            stopped = "RUN_INTERRUPTED"
            try:
                result = run_benchmark_suite(sf_node_budget=args.sf_nodes, stage_h=runner)
                input_sha256 = result["input_sha256"]
                stopped = None
            except StageHStopped as exc:
                stopped = str(exc)
            finally:
                receipt = runner.receipt(stopped, input_sha256)
                json.dump(receipt, output, indent=2, allow_nan=False)
                output.write("\n")
        if receipt["mode"] != "LLM_ASSISTED_PLANNING":
            print(f"stage-h: {stopped or 'no audited assisted decision within the matched budget'}", file=sys.stderr)
            return 1
        if args.stage_i_output:
            if not any(row["delivered"] for row in runner.experimental_pairs):
                print("stage-h: Stage H receipt saved; no Stage I result delivered within the matched budget", file=sys.stderr)
                return 1
            with args.stage_i_output.open("x", encoding="utf-8") as output:
                json.dump(runner.experimental_receipt(input_sha256), output, indent=2, allow_nan=False)
                output.write("\n")
    except (OSError, ValueError, ImportError, RuntimeError) as exc:
        print(f"stage-h: {exc}", file=sys.stderr)
        return 1
    return 0
