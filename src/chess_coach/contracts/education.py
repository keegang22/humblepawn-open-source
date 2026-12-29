"""Observable behavior and teaching vocabulary."""

from typing import Literal

from pydantic import NonNegativeInt

from .epistemic import EvidenceTag, FrozenContract, Identifier


class BehavioralHypothesis(FrozenContract):
    behavior_id: Identifier
    decision_id: Identifier
    category: Literal[
        "OBSERVABLE_ACTION",
        "OBSERVABLE_CONSEQUENCE",
        "ATTRACTIVE_CHARACTERISTIC",
        "MODEL_PREDICTED_TENDENCY",
        "PLAYER_SELF_REPORT",
        "POSSIBLE_MISCONCEPTION",
        "ESTABLISHED_KNOWLEDGE_GAP",
        "UNKNOWN_RATIONALE",
    ]
    misconception_labels: tuple[str, ...]
    earliest_self_report_divergence_ply: NonNegativeInt | None
    evidence_tag: EvidenceTag


class TeachingConcept(FrozenContract):
    concept_id: Identifier
    version: Identifier
    family: Identifier
    formal_definition: Identifier
    recognition_cues: tuple[str, ...]
    boundary_conditions: tuple[str, ...]
    allowed_wording: tuple[str, ...]
    forbidden_wording: tuple[str, ...]
    implementation_status: Literal["ACTIVE", "REGISTERED_ONLY", "EXPERIMENTAL"]
