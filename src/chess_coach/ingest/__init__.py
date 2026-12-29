"""01. Strict PGN/FEN validation, move parsing, clock/header extraction, and temporal cutoff."""

from __future__ import annotations

import io
import re
from collections.abc import Sequence
from dataclasses import dataclass

import chess
import chess.pgn

from chess_coach.contracts.chess_domain import (
    DecisionAction,
    GameContext,
    PositionHistory,
    RuleConfiguration,
    identity_digest,
)
from chess_coach.state import (
    DEFAULT_RULE_CONFIGURATION,
    IllegalStateTransitionError,
    build_position_history,
    enumerate_decision_actions,
)

MAX_PAYLOAD_BYTES = 2 * 1024 * 1024

STANDARD_VARIANTS = {"", "standard", "standard chess"}

# Headers known before the first move. Everything else (Result, ECO, Opening, PlyCount,
# annotations, unknown tags) can describe later play, so a cutoff removes it.
PRE_GAME_HEADERS = frozenset(
    {
        "Event",
        "Site",
        "Date",
        "UTCDate",
        "Round",
        "White",
        "Black",
        "WhiteElo",
        "BlackElo",
        "WhiteTitle",
        "BlackTitle",
        "WhiteFideId",
        "BlackFideId",
        "RatingSystem",
        "TimeControl",
        "Variant",
        "SetUp",
        "FEN",
    }
)

_CLK_RE = re.compile(r"\[%clk\s+(\d+):(\d{2}):(\d{2})(?:\.(\d+))?\]")
_TAG_LINE_RE = re.compile(r'^\s*\[([A-Za-z0-9_]+)\s+"((?:\\.|[^"\\])*)"\]\s*$')
_RESULT_TOKENS = frozenset({"1-0", "0-1", "1/2-1/2", "*"})
_MOVE_NUMBER_RE = re.compile(r"^\d+\.+$")
_NAG_RE = re.compile(r"^\$\d+$")
_TIME_CONTROL_SIMPLE_RE = re.compile(r"^(\d+)(?:\+(\d+))?$")


class IngestError(ValueError):
    """Structured error raised on invalid PGN/FEN input or unsupported variants."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class DecisionSnapshot:
    """Pre-decision immutable snapshot at a specific ply."""

    ply: int
    history: PositionHistory
    legal_actions: tuple[DecisionAction, ...]
    clock_ms: int | None
    played_move_uci: str | None


@dataclass(frozen=True)
class IngestedGame:
    """Complete strictly parsed game bounded at analysis_cutoff_ply if specified."""

    context: GameContext
    rule_config: RuleConfiguration
    moves_uci: tuple[str, ...]
    moves_san: tuple[str, ...]
    histories: tuple[PositionHistory, ...]
    actions_by_ply: tuple[tuple[DecisionAction, ...], ...]

    def snapshot_at(self, ply: int) -> DecisionSnapshot:
        """Return a strictly pre-decision snapshot at ply (zero future leakage)."""
        if ply < 0 or ply >= len(self.histories):
            raise IngestError("INVALID_PLY", f"ply {ply} outside [0, {len(self.histories) - 1}]")
        played = self.moves_uci[ply] if ply < len(self.moves_uci) else None
        return DecisionSnapshot(
            ply=ply,
            history=self.histories[ply],
            legal_actions=self.actions_by_ply[ply],
            clock_ms=self.context.clocks_ms_by_ply.get(ply),
            played_move_uci=played,
        )


def parse_clock_ms(comment: str) -> int | None:
    """Extract [%clk H:MM:SS(.d)] annotation as exact integer milliseconds."""
    match = _CLK_RE.search(comment)
    if not match:
        return None
    hours = int(match.group(1))
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    frac = match.group(4)
    ms_frac = 0
    if frac:
        padded = (frac + "000")[:3]
        ms_frac = int(padded)
    return ((hours * 3600) + (minutes * 60) + seconds) * 1000 + ms_frac


def parse_time_control(raw: str | None) -> dict[str, int | float | str] | None:
    """Parse standard PGN TimeControl header into structured fields."""
    if not raw or raw.strip() in {"", "-", "?"}:
        return None
    cleaned = raw.strip()
    match = _TIME_CONTROL_SIMPLE_RE.match(cleaned)
    if match:
        return {
            "base_seconds": int(match.group(1)),
            "increment_seconds": int(match.group(2) or 0),
        }
    return {"raw": cleaned}


def _parse_optional_rating(value: str | None) -> int | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped or stripped in {"?", "-"}:
        return None
    if stripped.isdigit():
        return int(stripped)
    return None


def validate_starting_fen(fen: str) -> chess.Board:
    """Structurally validate a 6-field standard-chess FEN before constructing any state."""
    if not isinstance(fen, str) or not fen.strip():
        raise IngestError("INVALID_FEN", "starting FEN is empty")
    parts = fen.strip().split()
    if len(parts) != 6:
        raise IngestError("INVALID_FEN", f"expected 6 FEN fields, got {len(parts)}")
    placement, turn_s, castling_s, ep_s, hmc_s, fmn_s = parts
    if turn_s not in {"w", "b"}:
        raise IngestError("INVALID_FEN", f"invalid side to move: {turn_s!r}")
    if not hmc_s.isdigit() or int(hmc_s) < 0:
        raise IngestError("INVALID_FEN", f"invalid halfmove clock: {hmc_s!r}")
    if not fmn_s.isdigit() or int(fmn_s) < 1:
        raise IngestError("INVALID_FEN", f"invalid fullmove number: {fmn_s!r}")

    ranks = placement.split("/")
    if len(ranks) != 8:
        raise IngestError("INVALID_FEN", f"expected 8 board ranks, got {len(ranks)}")
    valid_pieces = set("PNBRQKpnbrqk")
    for rank_idx, rank_str in enumerate(ranks):
        file_count = 0
        for ch in rank_str:
            if ch in "12345678":
                file_count += int(ch)
            elif ch in valid_pieces:
                if rank_idx in (0, 7) and ch in ("P", "p"):
                    raise IngestError("INVALID_FEN", "pawns are illegal on rank 1 or rank 8")
                file_count += 1
            else:
                raise IngestError("INVALID_FEN", f"invalid piece character {ch!r}")
        if file_count != 8:
            raise IngestError("INVALID_FEN", f"rank {8 - rank_idx} has {file_count} files")

    if castling_s != "-":
        if any(c not in "KQkq" for c in castling_s) or len(set(castling_s)) != len(castling_s):
            raise IngestError("INVALID_FEN", f"invalid castling field: {castling_s!r}")

    if ep_s != "-":
        if len(ep_s) != 2 or ep_s[0] not in "abcdefgh" or ep_s[1] not in "36":
            raise IngestError("INVALID_FEN", f"invalid en passant square: {ep_s!r}")
        if (turn_s == "w" and ep_s[1] != "6") or (turn_s == "b" and ep_s[1] != "3"):
            raise IngestError("INVALID_FEN", f"en passant square {ep_s!r} mismatches turn {turn_s!r}")

    try:
        board = chess.Board(fen.strip())
    except ValueError as exc:
        raise IngestError("INVALID_FEN", f"chess.Board rejected FEN: {exc}") from exc

    white_kings = list(board.pieces(chess.KING, chess.WHITE))
    black_kings = list(board.pieces(chess.KING, chess.BLACK))
    if len(white_kings) != 1 or len(black_kings) != 1:
        raise IngestError("INVALID_FEN", "standard chess requires exactly one king per side")
    if chess.square_distance(white_kings[0], black_kings[0]) <= 1:
        raise IngestError("INVALID_FEN", "kings cannot be adjacent")
    if board.was_into_check():
        raise IngestError("INVALID_FEN", "side not to move cannot already be in check")

    # Verify castling flags correspond to actual king/rook positions
    if "K" in castling_s and (
        board.piece_at(chess.E1) != chess.Piece(chess.KING, chess.WHITE)
        or board.piece_at(chess.H1) != chess.Piece(chess.ROOK, chess.WHITE)
    ):
        raise IngestError("INVALID_FEN", "invalid white kingside castling flag")
    if "Q" in castling_s and (
        board.piece_at(chess.E1) != chess.Piece(chess.KING, chess.WHITE)
        or board.piece_at(chess.A1) != chess.Piece(chess.ROOK, chess.WHITE)
    ):
        raise IngestError("INVALID_FEN", "invalid white queenside castling flag")
    if "k" in castling_s and (
        board.piece_at(chess.E8) != chess.Piece(chess.KING, chess.BLACK)
        or board.piece_at(chess.H8) != chess.Piece(chess.ROOK, chess.BLACK)
    ):
        raise IngestError("INVALID_FEN", "invalid black kingside castling flag")
    if "q" in castling_s and (
        board.piece_at(chess.E8) != chess.Piece(chess.KING, chess.BLACK)
        or board.piece_at(chess.A8) != chess.Piece(chess.ROOK, chess.BLACK)
    ):
        raise IngestError("INVALID_FEN", "invalid black queenside castling flag")

    if ep_s != "-":
        ep_sq = chess.parse_square(ep_s)
        if board.piece_at(ep_sq) is not None:
            raise IngestError("INVALID_FEN", f"en passant square {ep_s} must be empty")
        if turn_s == "w":
            origin_sq = ep_sq + 8
            pawn_sq = ep_sq - 8
            expected_pawn = chess.Piece(chess.PAWN, chess.BLACK)
        else:
            origin_sq = ep_sq - 8
            pawn_sq = ep_sq + 8
            expected_pawn = chess.Piece(chess.PAWN, chess.WHITE)
        if board.piece_at(origin_sq) is not None or board.piece_at(pawn_sq) != expected_pawn:
            raise IngestError("INVALID_FEN", f"en passant square {ep_s} is not reachable")

    return board


def _strip_comments_and_variations(movetext: str) -> list[str]:
    """Tokenize top-level mainline movetext to detect unconsumed or malformed tokens."""
    out: list[str] = []
    i = 0
    n = len(movetext)
    paren_depth = 0
    in_brace = False
    buf: list[str] = []

    def flush() -> None:
        if buf:
            token = "".join(buf).strip()
            buf.clear()
            if token:
                out.append(token)

    while i < n:
        ch = movetext[i]
        if in_brace:
            if ch == "}":
                in_brace = False
            i += 1
            continue
        if ch == ";":
            flush()
            while i < n and movetext[i] != "\n":
                i += 1
            continue
        if ch == "{":
            flush()
            in_brace = True
            i += 1
            continue
        if ch == "(":
            flush()
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            flush()
            if paren_depth == 0:
                raise IngestError("INGEST_PARSE_ERROR", "unmatched ')' in PGN movetext")
            paren_depth -= 1
            i += 1
            continue
        if paren_depth > 0:
            i += 1
            continue
        if ch.isspace():
            flush()
        else:
            buf.append(ch)
        i += 1

    flush()
    if in_brace:
        raise IngestError("INGEST_PARSE_ERROR", "unterminated '{' comment in PGN")
    if paren_depth != 0:
        raise IngestError("INGEST_PARSE_ERROR", "unterminated '(' variation in PGN")
    return out


def _extract_mainline_san_tokens(pgn_text: str) -> tuple[list[str], str | None]:
    """Split PGN headers from movetext and extract all mainline SAN tokens."""
    lines = pgn_text.splitlines()
    movetext_lines: list[str] = []
    in_headers = True
    for line in lines:
        stripped = line.strip()
        if in_headers:
            if not stripped:
                continue
            if _TAG_LINE_RE.match(line):
                continue
            in_headers = False
        movetext_lines.append(line)

    raw_tokens = _strip_comments_and_variations("\n".join(movetext_lines))
    san_tokens: list[str] = []
    result_token: str | None = None
    for tok in raw_tokens:
        if result_token is not None:
            raise IngestError(
                "INGEST_PARSE_ERROR",
                f"unconsumed token {tok!r} after game termination token {result_token!r}",
            )
        if tok in _RESULT_TOKENS:
            result_token = tok
            continue
        if _MOVE_NUMBER_RE.match(tok) or _NAG_RE.match(tok):
            continue
        # Handle move number glued to SAN like "1.e4" or "1...e5"
        glued = re.match(r"^\d+\.+(.+)$", tok)
        if glued:
            tok = glued.group(1)
        if tok in {"!", "?", "!!", "??", "!?", "?!"}:
            continue
        san_tokens.append(tok)
    return san_tokens, result_token


class StrictPgnVisitor(chess.pgn.BaseVisitor[dict]):
    """Strict chess.pgn.BaseVisitor aborting on errors, non-standard variants, or illegal moves."""

    def __init__(self) -> None:
        self.headers: dict[str, str] = {}
        self.starting_fen: str = chess.STARTING_FEN
        self.board: chess.Board | None = None
        self.moves_uci: list[str] = []
        self.moves_san: list[str] = []
        self.comments_by_ply: dict[int, str] = {}
        self.clocks_ms_by_ply: dict[int, int | None] = {}
        self.variation_depth: int = 0
        self.saw_result: str | None = None

    def begin_game(self) -> None:
        self.headers.clear()
        self.starting_fen = chess.STARTING_FEN
        self.board = None
        self.moves_uci.clear()
        self.moves_san.clear()
        self.comments_by_ply.clear()
        self.clocks_ms_by_ply.clear()
        self.variation_depth = 0
        self.saw_result = None

    def visit_header(self, tagname: str, tagvalue: str) -> None:
        self.headers[tagname] = tagvalue
        if tagname == "Variant":
            normalized = tagvalue.strip().lower()
            if normalized not in STANDARD_VARIANTS:
                raise IngestError(
                    "UNSUPPORTED_VARIANT",
                    f"non-standard chess variant {tagvalue!r} is unsupported in v1.0",
                )

    def end_headers(self) -> None:
        variant = self.headers.get("Variant", "").strip().lower()
        if variant not in STANDARD_VARIANTS:
            raise IngestError(
                "UNSUPPORTED_VARIANT",
                f"non-standard chess variant {self.headers.get('Variant')!r} is unsupported in v1.0",
            )
        if "FEN" in self.headers:
            self.starting_fen = self.headers["FEN"].strip()
            self.board = validate_starting_fen(self.starting_fen)
        else:
            self.starting_fen = chess.STARTING_FEN
            self.board = chess.Board()

    def begin_variation(self) -> chess.pgn.SkipType | None:
        self.variation_depth += 1
        return chess.pgn.SKIP

    def end_variation(self) -> None:
        if self.variation_depth > 0:
            self.variation_depth -= 1

    def visit_board(self, board: chess.Board) -> None:
        if self.board is None:
            self.board = validate_starting_fen(self.starting_fen)

    def visit_move(self, board: chess.Board, move: chess.Move) -> None:
        if self.variation_depth > 0:
            return
        if self.board is None:
            self.board = validate_starting_fen(self.starting_fen)
        if not self.board.is_legal(move):
            raise IngestError(
                "ILLEGAL_MOVE",
                f"illegal move {move.uci()!r} at ply {len(self.moves_uci) + 1}",
            )
        san = self.board.san(move)
        self.board.push(move)
        self.moves_uci.append(move.uci())
        self.moves_san.append(san)

    def visit_comment(self, comment: str) -> None:
        if self.variation_depth > 0:
            return
        ply = len(self.moves_uci)
        cleaned = comment.strip()
        if cleaned:
            existing = self.comments_by_ply.get(ply)
            self.comments_by_ply[ply] = f"{existing}\n{cleaned}" if existing else cleaned
            clk = parse_clock_ms(cleaned)
            if clk is not None:
                self.clocks_ms_by_ply[ply] = clk

    def visit_result(self, result: str) -> None:
        self.saw_result = result

    def handle_error(self, error: Exception) -> None:
        raise IngestError("INGEST_PARSE_ERROR", f"PGN parse error: {error}") from error

    def result(self) -> dict:
        return {
            "headers": dict(self.headers),
            "starting_fen": self.starting_fen,
            "moves_uci": tuple(self.moves_uci),
            "moves_san": tuple(self.moves_san),
            "comments_by_ply": dict(self.comments_by_ply),
            "clocks_ms_by_ply": dict(self.clocks_ms_by_ply),
            "saw_result": self.saw_result,
        }


def _build_ingested_game(
    *,
    source_format: str,
    starting_fen: str,
    headers: dict[str, str],
    moves_uci: tuple[str, ...],
    comments_by_ply: dict[int, str],
    clocks_ms_by_ply: dict[int, int | None],
    rule_config: RuleConfiguration,
    analysis_cutoff_ply: int | None,
    is_ephemeral: bool,
) -> IngestedGame:
    total_plies = len(moves_uci)
    if analysis_cutoff_ply is not None:
        if analysis_cutoff_ply < 0 or analysis_cutoff_ply > total_plies:
            raise IngestError(
                "INVALID_PLY",
                f"analysis_cutoff_ply {analysis_cutoff_ply} outside [0, {total_plies}]",
            )
        sliced_moves = moves_uci[:analysis_cutoff_ply]
        sliced_clocks = {
            ply: clk for ply, clk in clocks_ms_by_ply.items() if ply <= analysis_cutoff_ply
        }
        sliced_comments = {
            ply: txt for ply, txt in comments_by_ply.items() if ply <= analysis_cutoff_ply
        }
        effective_headers = {k: v for k, v in headers.items() if k in PRE_GAME_HEADERS}
        termination_header = None
    else:
        sliced_moves = moves_uci
        sliced_clocks = dict(clocks_ms_by_ply)
        sliced_comments = dict(comments_by_ply)
        effective_headers = dict(headers)
        termination_header = effective_headers.get("Termination")

    histories: list[PositionHistory] = []
    actions_by_ply: list[tuple[DecisionAction, ...]] = []
    try:
        for ply in range(len(sliced_moves) + 1):
            hist = build_position_history(starting_fen, sliced_moves[:ply])
            histories.append(hist)
            actions_by_ply.append(enumerate_decision_actions(hist, rule_config))
    except IllegalStateTransitionError as exc:
        raise IngestError("ILLEGAL_MOVE", exc.detail) from exc

    final_history = histories[-1]
    time_control_raw = effective_headers.get("TimeControl")
    rating_system = effective_headers.get("RatingSystem")
    if rating_system is None and ("Site" in effective_headers):
        site = effective_headers["Site"].lower()
        if "lichess" in site:
            rating_system = "lichess"
        elif "chess.com" in site:
            rating_system = "chess.com"

    game_id = identity_digest(
        source_format,
        starting_fen,
        sliced_moves,
        analysis_cutoff_ply,
    )
    context = GameContext(
        game_id=game_id,
        source_format="PGN" if source_format == "PGN" else "FEN",
        variant="standard",
        starting_fen=starting_fen,
        headers=effective_headers,
        white_rating=_parse_optional_rating(effective_headers.get("WhiteElo")),
        black_rating=_parse_optional_rating(effective_headers.get("BlackElo")),
        rating_system=rating_system,
        time_control_raw=time_control_raw,
        parsed_time_control=parse_time_control(time_control_raw),
        termination_header=termination_header,
        clocks_ms_by_ply=sliced_clocks,
        untrusted_comments_by_ply=sliced_comments,
        is_ephemeral=is_ephemeral,
        analysis_cutoff_ply=analysis_cutoff_ply,
    )
    return IngestedGame(
        context=context,
        rule_config=rule_config,
        moves_uci=final_history.moves_uci,
        moves_san=final_history.moves_san,
        histories=tuple(histories),
        actions_by_ply=tuple(actions_by_ply),
    )


def ingest_pgn(
    pgn_text: str,
    *,
    rule_config: RuleConfiguration = DEFAULT_RULE_CONFIGURATION,
    analysis_cutoff_ply: int | None = None,
    is_ephemeral: bool = False,
    max_payload_bytes: int = MAX_PAYLOAD_BYTES,
) -> IngestedGame:
    """Strictly parse a single standard-chess PGN with zero silent skips."""
    if not isinstance(pgn_text, str) or not pgn_text.strip():
        raise IngestError("INGEST_PARSE_ERROR", "empty PGN input")
    encoded = pgn_text.encode("utf-8")
    if len(encoded) > max_payload_bytes:
        raise IngestError(
            "PAYLOAD_TOO_LARGE",
            f"PGN payload size {len(encoded)} exceeds limit {max_payload_bytes}",
        )

    expected_san_tokens, _ = _extract_mainline_san_tokens(pgn_text)
    stream = io.StringIO(pgn_text)
    visitor = StrictPgnVisitor()
    parsed = chess.pgn.read_game(stream, Visitor=lambda: visitor)
    if parsed is None:
        raise IngestError("INGEST_PARSE_ERROR", "no PGN game found in payload")

    # Verify zero unconsumed move tokens remained in mainline movetext
    if len(parsed["moves_uci"]) != len(expected_san_tokens):
        raise IngestError(
            "INGEST_PARSE_ERROR",
            f"unconsumed or skipped tokens detected: parsed {len(parsed['moves_uci'])} moves "
            f"from {len(expected_san_tokens)} mainline tokens",
        )

    # The visitor can recognize a legal substring inside a malformed token.
    # Check every complete token against the SAN from the pre-move board.
    for ply, (token, san) in enumerate(zip(expected_san_tokens, parsed["moves_san"], strict=True), 1):
        token = re.sub(r"(?:[!?]{1,2})?(?:\$\d+)*\Z", "", token)
        if token.startswith("0-0"):
            token = token.replace("0", "O")
        if token != san:
            raise IngestError("INGEST_PARSE_ERROR", f"invalid SAN at ply {ply}")

    return _build_ingested_game(
        source_format="PGN",
        starting_fen=parsed["starting_fen"],
        headers=parsed["headers"],
        moves_uci=parsed["moves_uci"],
        comments_by_ply=parsed["comments_by_ply"],
        clocks_ms_by_ply=parsed["clocks_ms_by_ply"],
        rule_config=rule_config,
        analysis_cutoff_ply=analysis_cutoff_ply,
        is_ephemeral=is_ephemeral,
    )


def ingest_fen(
    starting_fen: str,
    moves: Sequence[str] = (),
    *,
    headers: dict[str, str] | None = None,
    clocks_ms_by_ply: dict[int, int | None] | None = None,
    rule_config: RuleConfiguration = DEFAULT_RULE_CONFIGURATION,
    analysis_cutoff_ply: int | None = None,
    is_ephemeral: bool = False,
) -> IngestedGame:
    """Strictly validate a FEN and optional UCI/SAN move sequence."""
    board = validate_starting_fen(starting_fen)
    normalized_fen = starting_fen.strip()
    effective_headers = dict(headers or {})
    variant = effective_headers.get("Variant", "").strip().lower()
    if variant not in STANDARD_VARIANTS:
        raise IngestError(
            "UNSUPPORTED_VARIANT",
            f"non-standard chess variant {effective_headers.get('Variant')!r} is unsupported in v1.0",
        )

    moves_uci: list[str] = []
    for ply_idx, raw_move in enumerate(moves, start=1):
        move: chess.Move | None = None
        try:
            candidate = chess.Move.from_uci(raw_move)
            if board.is_legal(candidate):
                move = candidate
        except ValueError:
            move = None
        if move is None:
            try:
                move = board.parse_san(raw_move)
            except ValueError as exc:
                raise IngestError(
                    "ILLEGAL_MOVE",
                    f"illegal or malformed move {raw_move!r} at ply {ply_idx}: {exc}",
                ) from exc
        if not board.is_legal(move):
            raise IngestError(
                "ILLEGAL_MOVE",
                f"illegal move {raw_move!r} at ply {ply_idx}",
            )
        board.push(move)
        moves_uci.append(move.uci())

    return _build_ingested_game(
        source_format="FEN",
        starting_fen=normalized_fen,
        headers=effective_headers,
        moves_uci=tuple(moves_uci),
        comments_by_ply={},
        clocks_ms_by_ply=dict(clocks_ms_by_ply or {}),
        rule_config=rule_config,
        analysis_cutoff_ply=analysis_cutoff_ply,
        is_ephemeral=is_ephemeral,
    )


def build_pre_decision_context(
    game: IngestedGame,
    cutoff_ply: int,
) -> IngestedGame:
    """Return a strictly pre-decision IngestedGame sliced at ply <= cutoff_ply."""
    return _build_ingested_game(
        source_format=game.context.source_format,
        starting_fen=game.context.starting_fen,
        headers=dict(game.context.headers),
        moves_uci=game.moves_uci,
        comments_by_ply=dict(game.context.untrusted_comments_by_ply),
        clocks_ms_by_ply=dict(game.context.clocks_ms_by_ply),
        rule_config=game.rule_config,
        analysis_cutoff_ply=cutoff_ply,
        is_ephemeral=game.context.is_ephemeral,
    )


__all__ = [
    "DecisionSnapshot",
    "IngestError",
    "IngestedGame",
    "MAX_PAYLOAD_BYTES",
    "StrictPgnVisitor",
    "build_pre_decision_context",
    "ingest_fen",
    "ingest_pgn",
    "parse_clock_ms",
    "parse_time_control",
    "validate_starting_fen",
]
