"""Deterministic FSRS reviews for automatically graded chess puzzles."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256

from fsrs import Card, Rating, Scheduler

from backend.app.schemas import DrillMemory, DrillStage

# Disable fuzzing so due dates remain deterministic across replays and tests.
_SCHEDULER = Scheduler(enable_fuzzing=False)
# Retained for clients displaying historical streak levels. Never used for due dates.
_STREAKS: tuple[DrillStage, ...] = ("4h", "1d", "3d", "1w", "2w", "1m")


def streak_tag(previous: str, passed: bool) -> DrillStage:
    if not passed:
        return _STREAKS[0]
    rank = next((i for i, tag in enumerate(_STREAKS) if tag == previous), 0)
    return _STREAKS[min(rank + 1, len(_STREAKS) - 1)]


def new_card(drill_id: str, due: datetime) -> Card:
    """Use a stable numeric identifier and explicit UTC dates, including for migrations."""
    if due.tzinfo is None:
        raise ValueError("A drill needs a timezone-aware due date")
    # 48-bit digest fits JSON/SQLite safe integers while remaining collision-resistant.
    identifier = int.from_bytes(sha256(drill_id.encode()).digest()[:6], "big")
    return Card(card_id=identifier, due=due.astimezone(timezone.utc))


def review(drill_id: str, stored: str | None, passed: bool, now: datetime) -> Card:
    """Older drills have no review timestamps. Start their FSRS history at first review."""
    if now.tzinfo is None:
        raise ValueError("A review needs a timezone-aware timestamp")
    now = now.astimezone(timezone.utc)
    card = Card.from_json(stored) if stored else new_card(drill_id, now)
    if card.last_review and now < card.last_review:
        raise ValueError("A review cannot precede the previous review")
    rating = Rating.Good if passed else Rating.Again
    updated, _ = _SCHEDULER.review_card(card, rating, review_datetime=now)
    return updated


def memory(stored: str | None, now: datetime) -> DrillMemory | None:
    if not stored:
        return None
    card = Card.from_json(stored)
    if card.last_review is None:
        return None
    return DrillMemory(
        stability_days=card.stability, difficulty=card.difficulty,
        retrievability=_SCHEDULER.get_card_retrievability(card, current_datetime=now),
        last_review=card.last_review.isoformat(), state=card.state.name.lower(),
    )
