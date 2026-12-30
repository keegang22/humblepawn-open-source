"""Re-exports for the local Stockfish 19 pool."""

from backend.app.engines.stockfish_pool import (
    AnalysisProfile,
    EngineLine,
    InvalidMoveError,
    InvalidPositionError,
    PositionAnalysis,
    StockfishPool,
    compute_binary_sha256,
    compute_config_hash,
    resolve_stockfish_binary,
    validate_fen,
    validate_move,
    validate_moves,
)

__all__ = [
    "AnalysisProfile",
    "EngineLine",
    "InvalidMoveError",
    "InvalidPositionError",
    "PositionAnalysis",
    "StockfishPool",
    "compute_binary_sha256",
    "compute_config_hash",
    "resolve_stockfish_binary",
    "validate_fen",
    "validate_move",
    "validate_moves",
]
