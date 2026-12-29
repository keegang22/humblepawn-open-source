"""Typed M0 configuration and fail-closed local artifact inventory."""

import hashlib
import statistics
import json
import platform
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    NonNegativeFloat,
    PositiveInt,
)

from .contracts.epistemic import Digest, Probability
from .contracts.oracles import ModelVariant

ROOT = Path(__file__).resolve().parents[2]
LOCAL = ROOT / "artifacts/local"
LOCK = ROOT / "artifacts/lock.json"


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ExperimentArm(Settings):
    sample_id: str = Field(min_length=1)
    compute_budget: PositiveInt
    score: float = Field(allow_inf_nan=False)


class MatchedAblation(Settings):
    feature: str
    baseline: tuple[ExperimentArm, ...]
    candidate: tuple[ExperimentArm, ...]

    def lift(self, feature: str) -> float | None:
        base = {row.sample_id: row for row in self.baseline}
        trial = {row.sample_id: row for row in self.candidate}
        if (self.feature != feature or not base or base.keys() != trial.keys()
                or len(base) != len(self.baseline) or len(trial) != len(self.candidate)
                or any(base[k].compute_budget != trial[k].compute_budget for k in base)):
            return None
        return statistics.mean(trial[k].score - base[k].score for k in base)


class Profile(Settings):
    provisional_uncalibrated: Literal[True]
    baseline_nodes: PositiveInt
    confirmation_nodes: PositiveInt
    max_nodes_per_game: PositiveInt
    multipv: PositiveInt
    threads: Literal[1]
    hash_mb: PositiveInt
    isolated_hash_reset: Literal[True]
    proof_max_plies: Literal[0, 4, 6, 8]
    maia_models: tuple[ModelVariant, ...] = Field(min_length=1)
    device: Literal["cpu"]


class Flag(Settings):
    enabled_by_default: Literal[False]


class Profiles(Settings):
    provisional_uncalibrated: Literal[True]
    profiles: dict[Literal["fast", "balanced", "deep", "maximum"], Profile] = Field(min_length=4)
    experimental_features: dict[
        Literal["pv_entropy", "v_hk", "voi_scheduler", "binprop_motifs", "residual_style"], Flag
    ] = Field(min_length=5)


class Thresholds(Settings):
    provisional_uncalibrated: Literal[True]
    practical_tolerance_e: Probability
    subtle_floor_e: Probability
    stable_subtle_cp: tuple[PositiveInt, PositiveInt]
    max_confirmation_gap_drift_e: Probability
    retained_reply_mass: Probability
    top_replies: PositiveInt
    preserve_omitted_mass: Literal[True]
    objective_loss_e_bands: tuple[Probability, Probability]
    outcome_expected_score_bands: tuple[Probability, Probability]
    findability_mass_bands: tuple[Probability, Probability]
    severity: dict[str, str] = Field(min_length=7, max_length=7)
    missing_axis: Literal["UNKNOWN"]


class Price(Settings):
    model: str
    input: NonNegativeFloat
    cached_input: NonNegativeFloat
    output: NonNegativeFloat
    source: HttpUrl


class Providers(Settings):
    enabled: bool
    allowed: tuple[Literal["openai", "gemini"], ...] = ()
    per_request_usd: NonNegativeFloat = 0.05
    timeout_seconds: PositiveInt
    max_retries: int = Field(ge=0, le=2)
    max_input_tokens: PositiveInt
    max_output_tokens: PositiveInt
    daily_usd: NonNegativeFloat
    monthly_usd: NonNegativeFloat
    pricing_date: date
    usd_per_million: dict[Literal["openai", "gemini"], Price] = Field(min_length=2)


class RegisteredConcept(Settings):
    concept_id: str
    implementation_status: Literal["ACTIVE", "REGISTERED_ONLY", "EXPERIMENTAL"]
    formal_definition: str
    detection_algorithm: str
    required_history: str
    board_predicates: tuple[str, ...]
    supporting_evidence: tuple[str, ...]
    tactical_validation_requirements: str
    counterexamples: tuple[str, ...]
    allowed_wording: tuple[str, ...]
    forbidden_wording: tuple[str, ...]
    positive_negative_tests: tuple[str, ...]
    supported_evidence_strength: str
    computational_cost: str


class Registry(Settings):
    version: str
    concepts: tuple[RegisteredConcept, ...] = Field(min_length=1)

    def active_concept_ids(self) -> frozenset[str]:
        return frozenset(
            c.concept_id for c in self.concepts if c.implementation_status == "ACTIVE"
        )

    def registered_only_concept_ids(self) -> frozenset[str]:
        return frozenset(
            c.concept_id for c in self.concepts if c.implementation_status == "REGISTERED_ONLY"
        )


class Configuration(Settings):
    profiles: Profiles
    thresholds: Thresholds
    providers: Providers
    concepts_registry: Registry


def rating_band(rating: int) -> Literal[1, 2, 3, 4]:
    """Shared learner bands: below 1100, below 1700, below 2100, and above."""
    return 1 if rating < 1100 else 2 if rating < 1700 else 3 if rating < 2100 else 4


def load_settings() -> Configuration:
    return Configuration.model_validate(
        {
            name: yaml.safe_load((ROOT / f"configs/{name}.yaml").read_text(encoding="utf8"))
            for name in Configuration.model_fields
        }
    )


class Asset(Settings):
    kind: Literal["stockfish", "maia3", "source"]
    url: HttpUrl
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    sha256: Digest
    member: str | None = None
    binary_sha256: Digest | None = None


def assets() -> dict[str, Asset]:
    return {
        name: Asset.model_validate(row)
        for name, row in json.loads(LOCK.read_bytes())["assets"].items()
    }


def native_archive() -> str:
    if platform.system() == "Darwin":
        return "stockfish-macos-universal.tar.gz"
    if platform.machine().lower() in {"amd64", "x86_64"}:
        if platform.system() == "Windows":
            return "stockfish-windows-x86-64-universal.zip"
        if platform.system() == "Linux":
            return "stockfish-linux-x86-64-universal.tar.gz"
    raise RuntimeError("no locked Stockfish build for this platform")


def verify_file(path: Path, expected: str) -> str:
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch for {path.name}: expected {expected}, got {actual}")
    return actual


def verify_local(
    directory: Path | None = None, *, require_defaults: bool = False
) -> dict[str, str]:
    """Check all present files, including optional archives and Syzygy tables."""
    directory = LOCAL if directory is None else directory
    locked = assets()
    expected = {name: asset.sha256 for name, asset in locked.items()}
    for asset in locked.values():
        if asset.kind == "stockfish":
            if not asset.member or not asset.binary_sha256:
                raise ValueError("missing Stockfish member or executable digest")
            expected[Path(asset.member).name] = asset.binary_sha256
    expected.update(json.loads(LOCK.read_bytes())["syzygy"]["files"])
    verified = {}
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("symlinks are not allowed in the artifact directory")
        if path.is_file():
            name = path.relative_to(directory).as_posix()
            if name not in expected:
                raise ValueError(f"unlocked artifact: {name}")
            verified[name] = verify_file(path, expected[name])
    if require_defaults:
        binary = Path(locked[native_archive()].member).name
        missing = {binary, "maia3-5m.pt"} - verified.keys()
        if missing:
            raise FileNotFoundError("missing local artifacts: " + ", ".join(sorted(missing)))
    return verified
