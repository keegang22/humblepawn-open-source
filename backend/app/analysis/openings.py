"""ECO opening EPD lookup and clean-room Divider-style game phase classification."""

from __future__ import annotations

import csv
import functools
import io
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.pgn

from backend.app.schemas import GamePhase

DEFAULT_OPENINGS_DIR = Path(__file__).resolve().parents[2] / "data" / "openings"
_STARTING_EPD = chess.Board().epd()
ENDGAME_PIECE_THRESHOLD = 6
MIDDLEGAME_PIECE_THRESHOLD = 10
BACK_RANK_MIN_PIECES = 4
MIXEDNESS_MIDDLEGAME_THRESHOLD = 30

_MAJOR_AND_MINOR_TYPES = (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT)


@dataclass(frozen=True, slots=True)
class OpeningEntry:
    """Represents a single ECO opening indexed by its position EPD."""

    eco: str
    name: str
    pgn: str
    epd: str
    ply: int


def board_to_epd(board: chess.Board) -> str:
    """Return the EPD string (FEN without move counters) for a board."""
    return board.epd()


def _replay_pgn_to_epd(pgn_text: str) -> tuple[str, int]:
    """Replay a PGN move sequence with python-chess and return (epd, ply)."""
    game = chess.pgn.read_game(io.StringIO(pgn_text))
    if game is None:
        raise ValueError(f"Could not parse opening PGN: {pgn_text!r}")
    board = game.board()
    ply = 0
    for move in game.mainline_moves():
        board.push(move)
        ply += 1
    return board_to_epd(board), ply


def load_openings(openings_dir: Path | str | None = None) -> dict[str, OpeningEntry]:
    """Load lichess-org/chess-openings TSV files and index them by EPD."""
    directory = Path(openings_dir) if openings_dir is not None else DEFAULT_OPENINGS_DIR
    if not directory.exists():
        raise FileNotFoundError(f"Openings directory not found: {directory}")

    tsv_files = sorted(directory.glob("*.tsv"))
    if not tsv_files:
        raise FileNotFoundError(f"No .tsv opening files found in: {directory}")

    index: dict[str, OpeningEntry] = {}
    for tsv_path in tsv_files:
        with tsv_path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle, delimiter="\t")
            for row in reader:
                eco = (row.get("eco") or "").strip()
                name = (row.get("name") or "").strip()
                pgn = (row.get("pgn") or "").strip()
                if not pgn:
                    continue
                epd, ply = _replay_pgn_to_epd(pgn)
                # Keep first TSV entry on transposition collisions for deterministic naming.
                if epd not in index:
                    index[epd] = OpeningEntry(
                        eco=eco,
                        name=name,
                        pgn=pgn,
                        epd=epd,
                        ply=ply,
                    )
    return index


@functools.lru_cache(maxsize=1)
def get_opening_index() -> dict[str, OpeningEntry]:
    """Return a cached EPD -> OpeningEntry index from the default openings directory."""
    return load_openings()


def identify_opening(
    source: chess.Board | chess.pgn.Game | str,
    index: dict[str, OpeningEntry] | None = None,
) -> OpeningEntry | None:
    """Identify the deepest matching opening for a board, parsed Game, or PGN string."""
    opening_index = index if index is not None else get_opening_index()

    if isinstance(source, chess.Board):
        return opening_index.get(board_to_epd(source))

    if isinstance(source, str):
        game = chess.pgn.read_game(io.StringIO(source))
        if game is None:
            return None
    else:
        game = source

    board = game.board()
    best_match = opening_index.get(board_to_epd(board))
    for move in game.mainline_moves():
        board.push(move)
        match = opening_index.get(board_to_epd(board))
        if match is not None:
            best_match = match
    return best_match


def is_opening_book_position(board: chess.Board) -> bool:
    """Return True if the exact position is the starting position or matches the opening book."""
    return board.epd() == _STARTING_EPD or identify_opening(board) is not None


def count_majors_and_minors(board: chess.Board) -> int:
    """Count all non-pawn, non-king pieces (Q, R, B, N) on the board for both sides."""
    total = 0
    for piece_type in _MAJOR_AND_MINOR_TYPES:
        total += chess.popcount(board.pieces_mask(piece_type, chess.WHITE))
        total += chess.popcount(board.pieces_mask(piece_type, chess.BLACK))
    return total


def is_back_rank_sparse(
    board: chess.Board,
    *,
    min_pieces: int = BACK_RANK_MIN_PIECES,
) -> bool:
    """Return True when either side has fewer than min_pieces left on its home rank."""
    white_rank_1 = chess.popcount(board.occupied_co[chess.WHITE] & chess.BB_RANK_1)
    black_rank_8 = chess.popcount(board.occupied_co[chess.BLACK] & chess.BB_RANK_8)
    return white_rank_1 < min_pieces or black_rank_8 < min_pieces


def compute_mixedness_score(board: chess.Board) -> int:
    """Score cross-rank intermingling and invasion over all 49 overlapping 2x2 windows.

    Clean-room implementation inspired by Lichess Divider-style phase heuristics:
    returns 0 for completely separated armies and rises sharply as pieces engage
    across the center or infiltrate the opponent's ranks.
    """
    white_occ = board.occupied_co[chess.WHITE]
    black_occ = board.occupied_co[chess.BLACK]
    score = 0

    for rank_idx in range(7):
        for file_idx in range(7):
            region_mask = (
                chess.BB_SQUARES[chess.square(file_idx, rank_idx)]
                | chess.BB_SQUARES[chess.square(file_idx + 1, rank_idx)]
                | chess.BB_SQUARES[chess.square(file_idx, rank_idx + 1)]
                | chess.BB_SQUARES[chess.square(file_idx + 1, rank_idx + 1)]
            )
            white_count = chess.popcount(white_occ & region_mask)
            black_count = chess.popcount(black_occ & region_mask)
            if white_count == 0 and black_count == 0:
                continue

            if rank_idx == 0:
                # Black pieces penetrating White's first two ranks
                if black_count > 0:
                    score += black_count * 4 + white_count * 2
            elif rank_idx == 6:
                # White pieces penetrating Black's last two ranks
                if white_count > 0:
                    score += white_count * 4 + black_count * 2
            else:
                if white_count > 0 and black_count > 0:
                    score += min(white_count, black_count) * 4 + abs(white_count - black_count)
                if rank_idx >= 4 and white_count > 0:
                    # White pieces crossing into Black's half (ranks 5-7)
                    score += white_count
                elif rank_idx <= 2 and black_count > 0:
                    # Black pieces crossing into White's half (ranks 2-4)
                    score += black_count

    return score


def classify_game_phase(source: chess.Board | str) -> GamePhase:
    """Classify a chess position as 'opening', 'middlegame', or 'endgame'.

    Uses three clean-room Divider-style criteria:
    1. Non-pawn, non-king piece count (<= 6 endgame, <= 10 middlegame).
    2. Back-rank development sparsity (< 4 White pieces on rank 1 or < 4 Black on rank 8).
    3. Cross-rank piece mixedness score across all 2x2 board regions.
    """
    board = chess.Board(source) if isinstance(source, str) else source
    majors_and_minors = count_majors_and_minors(board)

    if majors_and_minors <= ENDGAME_PIECE_THRESHOLD:
        return "endgame"
    if majors_and_minors <= MIDDLEGAME_PIECE_THRESHOLD:
        return "middlegame"
    if is_back_rank_sparse(board):
        return "middlegame"
    if compute_mixedness_score(board) >= MIXEDNESS_MIDDLEGAME_THRESHOLD:
        return "middlegame"
    return "opening"
