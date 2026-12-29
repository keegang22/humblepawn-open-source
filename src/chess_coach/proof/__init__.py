"""16. Horizon-bounded tactical proof subsystem (prover + independent checker)."""

from chess_coach.proof.checker import certify_proof_certificate, verify_proof_certificate
from chess_coach.proof.prover import INF, MAX_HORIZON_PLIES, prove_forced_mate

__all__ = [
    "INF",
    "MAX_HORIZON_PLIES",
    "certify_proof_certificate",
    "prove_forced_mate",
    "verify_proof_certificate",
]
