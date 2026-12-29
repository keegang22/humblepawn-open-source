"""Website bridge to the standalone engine's versioned position API."""

from __future__ import annotations

import asyncio
import io
from itertools import islice
import logging
import os
from pathlib import Path
import time
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

import chess
import chess.pgn
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
import httpx
import jwt
from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from backend.app.engines.stockfish_pool import StockfishPool


logger = logging.getLogger(__name__)
Tier = Literal["RULES_ONLY", "OBJECTIVE_ONLY", "FULL_DETERMINISTIC"]
Availability = Literal["AVAILABLE", "UNAVAILABLE"]
RankingVerdict = Literal["UNRESOLVED", "UNAVAILABLE", "PRACTICALLY_CLOSE", "STABLE_SEARCH_PREFERENCE",
                         "PROVEN_OUTCOME_DIFFERENCE"]


class EvidenceSection(BaseModel):
    section: Literal["summary", "mechanism", "recognition_question", "variations", "uncertainty"]
    heading: str | None = Field(default=None, max_length=120)
    text: str = Field(min_length=1, max_length=4000)


class WebsiteEngineAnalysis(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    game_id: str
    ply: int
    played_san: str
    tier: Tier
    ranking_verdict: RankingVerdict
    capabilities: dict[str, Availability]
    degradations: tuple[str, ...]
    sections: tuple[EvidenceSection, ...]


class _Verification(BaseModel):
    passed: Literal[True]


class _Report(BaseModel):
    selection_provider: Literal["deterministic"]
    verification_result: _Verification
    sections: tuple[EvidenceSection, ...] = Field(max_length=12)


class _Publication(BaseModel):
    report: _Report
    verification: _Verification


class _PositionResponse(BaseModel):
    fen: str
    ranking_verdict: RankingVerdict
    degradation_tier: Tier
    capabilities_used: dict[str, Availability]
    degradations: tuple[str, ...] = Field(max_length=24)
    coaching: _Publication | None


class EngineUnavailable(RuntimeError):
    """The bridge could not deliver a verified result from the engine."""


def _position_request(pgn: str, ply: int) -> tuple[dict, str, str]:
    game = chess.pgn.read_game(io.StringIO(pgn))
    if game is None or game.errors:
        raise ValueError("Analysis requires a valid game record.")
    board = game.board()
    if type(board) is not chess.Board or board.chess960 or not board.is_valid():
        raise ValueError("Engine analysis supports standard chess positions.")
    moves = list(islice(game.mainline_moves(), ply))
    if len(moves) != ply:
        raise ValueError("The selected move was not found in this game.")
    starting_fen = board.fen(en_passant="fen")
    for move in moves[:-1]:
        board.push(move)
    played = moves[-1]
    if not board.is_legal(played):
        raise ValueError("The selected move is illegal.")
    mover, opponent = ("White", "Black") if board.turn == chess.WHITE else ("Black", "White")
    ratings = []
    for side in (mover, opponent):
        elo = game.headers.get(f"{side}Elo", "")
        value = int(elo) if 1 <= len(elo) <= 4 and elo.isascii() and elo.isdecimal() else 0
        ratings.append(value if 100 <= value <= 3500 else None)
    return {
        "fen": starting_fen, "moves_uci": [move.uci() for move in moves[:-1]], "played_move_uci": played.uci(),
        "self_elo": ratings[0], "oppo_elo": ratings[1], "selector_provider": "deterministic",
        "profile_name": "fast", "stockfish_enabled": True, "maia3_enabled": True,
    }, board.fen(), board.san(played)


class RebuiltEngine:
    def __init__(self, endpoint: httpx.URL, key: Ed25519PrivateKey,
                 *, transport: httpx.ASGITransport | None = None) -> None:
        self._endpoint = endpoint
        self._key = key
        self._embedded = transport is not None
        self._http = httpx.AsyncClient(
            transport=transport,
            trust_env=False, follow_redirects=False,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
            timeout=httpx.Timeout(15, connect=2, pool=0.2),
        )

    @classmethod
    def configured(cls, pool: StockfishPool) -> RebuiltEngine | None:
        if os.environ.get("HUMBLEPAWN_ENGINE_MODE") == "stockfish-only":
            from chess_coach.api.embedded import create_position_service

            key = Ed25519PrivateKey.generate()
            service = create_position_service(
                key.public_key(), pool.reserve_process_slot, hash_mb=pool.hash_mb,
            )
            return cls(
                httpx.URL("http://127.0.0.1/v1/analyze/position"), key,
                transport=httpx.ASGITransport(app=service, raise_app_exceptions=False),
            )
        service_url = os.environ.get("HUMBLEPAWN_ENGINE_URL", "").strip()
        key_file = os.environ.get("HUMBLEPAWN_ENGINE_SIGNING_KEY_FILE", "").strip()
        if not service_url and not key_file:
            return None
        try:
            endpoint = httpx.URL(service_url)
            loopback = endpoint.host in {"127.0.0.1", "::1", "localhost"}
            if (not endpoint.host or endpoint.userinfo or endpoint.query or endpoint.fragment
                    or endpoint.path != "/" or not (endpoint.scheme == "https" or loopback and endpoint.scheme == "http")):
                raise ValueError("Invalid engine service address")
            key = load_pem_private_key(Path(key_file).read_bytes(), password=None)
            if not isinstance(key, Ed25519PrivateKey):
                raise ValueError("Invalid engine grant key")
        except (OSError, ValueError, TypeError, UnsupportedAlgorithm, httpx.InvalidURL):
            logger.error("The rebuilt Analysis service has invalid connection settings")
            return None
        return cls(endpoint.copy_with(path="/v1/analyze/position"), key)

    async def close(self) -> None:
        await self._http.aclose()

    async def analyze(self, pgn: str, game_id: str, ply: int) -> WebsiteEngineAnalysis:
        payload, expected_fen, played_san = await asyncio.to_thread(_position_request, pgn, ply)
        if self._embedded:
            payload["maia3_enabled"] = False
        now = int(time.time())
        grant = jwt.encode({
            "iss": "humblepawn", "aud": "chess-coach-engine", "scope": "engine:use",
            "tenant_id": "website-analysis", "sub": uuid4().hex, "iat": now, "exp": now + 60,
        }, self._key, algorithm="EdDSA")
        try:
            raw = bytearray()
            async with asyncio.timeout(60 if self._embedded else 18), self._http.stream(
                "POST", self._endpoint, json=payload, headers={"Authorization": f"Bearer {grant}"},
            ) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    raw.extend(chunk)
                    if len(raw) > 1024 * 1024:
                        logger.warning("Rebuilt engine response exceeded size limit")
                        raise EngineUnavailable("Engine response exceeds the expected size")
            result = _PositionResponse.model_validate_json(raw)
            if chess.Board(result.fen).fen() != expected_fen:
                logger.warning("Rebuilt engine response position mismatch")
                raise EngineUnavailable("Engine response position does not match the request")
        except httpx.HTTPStatusError as exc:
            logger.warning("Rebuilt engine returned HTTP %s", exc.response.status_code)
            raise EngineUnavailable("Engine position analysis unavailable") from exc
        except (TimeoutError, httpx.HTTPError, ValueError) as exc:
            logger.warning("Rebuilt engine request failed (%s)", type(exc).__name__)
            raise EngineUnavailable("Engine position analysis unavailable") from exc

        return WebsiteEngineAnalysis(
            game_id=game_id, ply=ply, played_san=played_san, tier=result.degradation_tier,
            ranking_verdict=result.ranking_verdict, capabilities=result.capabilities_used,
            degradations=result.degradations, sections=result.coaching.report.sections if result.coaching else (),
        )
