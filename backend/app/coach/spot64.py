"""Validate take-back frame IDs and account for server-funded responses, even late ones."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from backend.app.coach.providers import (
    create_gemini_client, log_transport_failure, request_bytes, response_usage, transport_reason,
)
from backend.app.coach.router import _strip_json_fences
from backend.app.coach.routing import _supports_minimal_thinking, get_configured_models
from backend.app.db import get_connection, init_db, is_postgres_mode, sqlite_database_file
from backend.app.pricing import MODEL_PRICING
from backend.app.schemas import Spot64Frame, Spot64FrameSelection
from backend.app.services.spend import (
    MAX_OUTPUT_TOKENS, SpendBlocked, _is_spend_cap_reached, reserve_call, settle_call,
    transport_failed,
)

SPOT64_TIMEOUT_SECONDS = 0.5
DETERMINISTIC_SPOT64_MODEL = "deterministic-top2"


def validate_spot64_selection(
    raw_text: str | None,
    frame_count: int,
) -> tuple[list[int] | None, str | None]:
    """Strictly validate that Gemini returned ONLY {"frame_ids": [valid unique ints]}."""
    if frame_count <= 0:
        return None, "no_frames"
    if not raw_text or not raw_text.strip():
        return None, "empty_response"

    cleaned = _strip_json_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
    except Exception:
        return None, "invalid_json"

    if not isinstance(parsed, dict) or set(parsed.keys()) != {"frame_ids"}:
        return None, "schema_error"

    raw_ids = parsed["frame_ids"]
    if not isinstance(raw_ids, list) or not (1 <= len(raw_ids) <= 2):
        return None, "invalid_frame_ids"

    for item in raw_ids:
        # Reject bool (subclass of int in Python), float, str, and out-of-range IDs.
        if not isinstance(item, int) or isinstance(item, bool):
            return None, "invalid_frame_ids"
        if item < 0 or item >= frame_count:
            return None, "invalid_frame_ids"

    if len(set(raw_ids)) != len(raw_ids):
        return None, "invalid_frame_ids"

    try:
        validated = Spot64FrameSelection.model_validate(parsed)
    except Exception:
        return None, "schema_error"

    return list(validated.frame_ids), None


def _call_spot64_gemini(
    *,
    client: Any,
    model_name: str,
    thinking_level: str,
    prompt: str,
    timeout_seconds: float,
    db_path: Path | str | None,
    user_id: str | None,
) -> str | None:
    """Execute one zero-prose Spot64 frame-selection call returning only integer IDs."""
    system = (
        "You are a fast chess coaching fact selector. "
        "Pick the 1 or 2 most helpful, concrete factual frame IDs explaining why the user's "
        "last move is a blunder. Respond ONLY with JSON matching {\"frame_ids\": [int, ...]}. "
        "Never output prose or explanations."
    )
    schema = Spot64FrameSelection.model_json_schema()
    # This worker can outlive the display deadline. Own the reservation until it finishes.
    with closing(get_connection(db_path)) as ledger:
        call_id = reserve_call(
            ledger, request_id=uuid.uuid4().hex, attempt=0, endpoint="sparring.spot64",
            user_id=user_id, byok=False, task="spot64", provider="gemini", model=model_name,
            input_bytes=request_bytes(system, prompt, schema),
        )
        try:
            interaction = client.interactions.create(
                model=model_name, system_instruction=system, input=prompt,
                generation_config={"thinking_level": thinking_level, "max_output_tokens": MAX_OUTPUT_TOKENS},
                response_format={"type": "text", "mime_type": "application/json", "schema": schema},
                store=False, automatic_continuation=False, timeout=timeout_seconds,
            )
        except Exception as exc:
            transport_failed(ledger, call_id)
            log_transport_failure(exc)
            raise
        settle_call(ledger, call_id, response_usage(interaction))
    return getattr(interaction, "output_text", None)


def _format_spot64_prompt(frames: list[Spot64Frame], played_san: str, win_pct_drop: float) -> str:
    lines = [
        f"Played move: {played_san} (drops {win_pct_drop:.1f}% Win%).",
        "Select up to 2 best frame_ids (0-indexed) to show during a live take-back prompt:",
    ]
    for frame in frames:
        lines.append(f"[{frame.frame_id}] ({frame.category}) {frame.text}")
    return "\n".join(lines)


def _select_spot64_with_connection(
    frames: list[Spot64Frame],
    *,
    played_san: str,
    win_pct_drop: float,
    conn: sqlite3.Connection,
    db_path: Path | str | None,
    user_id: str | None,
    client: Any | None,
    timeout_seconds: float,
) -> tuple[list[int], list[Spot64Frame], Literal["gemini", "deterministic_fallback"], str | None, str]:
    fallback_frames = frames[:2]
    fallback_ids = [f.frame_id for f in fallback_frames]

    if not frames:
        return [], [], "deterministic_fallback", "no_frames", DETERMINISTIC_SPOT64_MODEL

    # Hard spend circuit breaker BEFORE any LLM call
    if _is_spend_cap_reached(conn):
        return (
            fallback_ids,
            fallback_frames,
            "deterministic_fallback",
            "spend_cap_reached",
            DETERMINISTIC_SPOT64_MODEL,
        )

    fast_model, _ = get_configured_models()
    if MODEL_PRICING.get(fast_model, {}).get("provider") != "gemini":
        return (fallback_ids, fallback_frames, "deterministic_fallback",
                "unpriced_model", DETERMINISTIC_SPOT64_MODEL)
    resolved_client = client
    if resolved_client is None:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            return (
                fallback_ids,
                fallback_frames,
                "deterministic_fallback",
                "missing_api_key",
                DETERMINISTIC_SPOT64_MODEL,
            )
        try:
            resolved_client = create_gemini_client(api_key)
        except Exception as exc:
            return (
                fallback_ids,
                fallback_frames,
                "deterministic_fallback",
                f"client_error:{type(exc).__name__}",
                DETERMINISTIC_SPOT64_MODEL,
            )

    thinking_level = "minimal" if _supports_minimal_thinking(fast_model) else "low"
    prompt = _format_spot64_prompt(frames, played_san, win_pct_drop)
    effective_timeout = max(0.05, float(timeout_seconds))

    # Do NOT use `with ThreadPoolExecutor(...)` because __exit__ waits for slow threads to finish.
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="spot64-select")
    try:
        future = executor.submit(
            _call_spot64_gemini,
            db_path=db_path,
            user_id=user_id,
            client=resolved_client,
            model_name=fast_model,
            thinking_level=thinking_level,
            prompt=prompt,
            timeout_seconds=effective_timeout,
        )
        raw_text = future.result(timeout=effective_timeout)
    except SpendBlocked as exc:
        return (fallback_ids, fallback_frames, "deterministic_fallback", str(exc),
                DETERMINISTIC_SPOT64_MODEL)
    except FuturesTimeoutError:
        return (
            fallback_ids,
            fallback_frames,
            "deterministic_fallback",
            f"timeout_{effective_timeout:g}s",
            DETERMINISTIC_SPOT64_MODEL,
        )
    except Exception as exc:
        return (
            fallback_ids,
            fallback_frames,
            "deterministic_fallback",
            transport_reason(exc),
            DETERMINISTIC_SPOT64_MODEL,
        )
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    selected_ids, err_reason = validate_spot64_selection(raw_text, len(frames))
    if selected_ids is None:
        return (
            fallback_ids,
            fallback_frames,
            "deterministic_fallback",
            err_reason,
            DETERMINISTIC_SPOT64_MODEL,
        )

    selected_frames = [frames[fid] for fid in selected_ids]
    return selected_ids, selected_frames, "gemini", None, fast_model


def select_spot64_frames(
    frames: list[Spot64Frame],
    *,
    played_san: str,
    win_pct_drop: float,
    db_path: Path | str | None = None,
    conn: sqlite3.Connection | None = None,
    user_id: str | None = None,
    client: Any | None = None,
    timeout_seconds: float = SPOT64_TIMEOUT_SECONDS,
) -> tuple[list[int], list[Spot64Frame], Literal["gemini", "deterministic_fallback"], str | None, str]:
    """Select 1-2 pre-verified Spot64 frame IDs via GEMINI_FAST_MODEL with hard 0.5s fallback."""
    if conn is not None:
        if not is_postgres_mode():
            db_path = sqlite_database_file(conn)
            if not db_path:
                raise ValueError("A file-backed database is required for threaded Spot64 accounting")
        return _select_spot64_with_connection(
            frames,
            played_san=played_san,
            win_pct_drop=win_pct_drop,
            conn=conn, db_path=db_path, user_id=user_id,
            client=client,
            timeout_seconds=timeout_seconds,
        )

    resolved_path = init_db(db_path)
    with closing(get_connection(resolved_path)) as owned_conn:
        return _select_spot64_with_connection(
            frames,
            played_san=played_san,
            win_pct_drop=win_pct_drop,
            conn=owned_conn, db_path=resolved_path, user_id=user_id,
            client=client,
            timeout_seconds=timeout_seconds,
        )
