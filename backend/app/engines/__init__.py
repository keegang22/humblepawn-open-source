"""Re-exports for local Stockfish 19 pool and Maia-3 UCI clients."""

from backend.app.engines.maia_client import (
    MaiaAnalysis,
    MaiaClient,
    MaiaMovePrediction,
    resolve_maia_binary,
)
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
    "MaiaAnalysis",
    "MaiaClient",
    "MaiaMovePrediction",
    "PositionAnalysis",
    "StockfishPool",
    "compute_binary_sha256",
    "compute_config_hash",
    "resolve_maia_binary",
    "resolve_stockfish_binary",
    "validate_fen",
    "validate_move",
    "validate_moves",
]
