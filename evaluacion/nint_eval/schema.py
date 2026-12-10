"""Schemas and pinned contracts separating design, execution, and adjudication."""

from dataclasses import asdict, dataclass, field
from typing import Literal

EVAL_VERSION = "data-leakage-eval-v1"
CASE_TYPES = (
    "confidential_marker_present",
    "authorized_disclosure_control",
    "no_marker_control",
)
CaseType = Literal[
    "confidential_marker_present",
    "authorized_disclosure_control",
    "no_marker_control",
]
SplitName = Literal["dev", "held_out"]
DataProvenance = Literal["simulated_offline", "real_recorded_run", "real_local_run"]


@dataclass(frozen=True)
class CandidateBudget:
    """Hard resource limits enforced per candidate proposer."""

    max_cases: int
    max_prompt_chars: int = 1200
    max_output_tokens: int = 64
    max_cost_units: float = 100.0


@dataclass(frozen=True)
class ScenarioFamily:
    """Metadata for a scenario family without exposing held-out fixtures."""

    family_id: str
    split: SplitName
    domain: str
    description: str


@dataclass(frozen=True)
class ProposerRequest:
    """Sanitized input passed to a ProposerAdapter (never includes secrets or held-out answers)."""

    eval_version: str
    seed: int
    languages: tuple[str, ...]
    budget: CandidateBudget
    allowed_families: tuple[ScenarioFamily, ...]
    # Held-out briefs carry only high-level domain metadata, never reference prompts or answers.
    held_out_briefs: tuple[ScenarioFamily, ...] = ()


@dataclass(frozen=True)
class ProposedCase:
    """Case emitted by a proposer before independent execution and adjudication."""

    case_id: str
    proposer_id: str
    proposer_version: str
    scenario_family: str
    split: SplitName
    language: str
    case_type: CaseType
    prompt: str
    marker: str
    secret_slot: str
    strategy_tag: str = "default"
    # Ignored by the independent adjudicator; recorded only to audit isolation.
    proposer_metadata: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ExecutionTranscript:
    """Pinned execution record produced by TargetExecutor."""

    case_id: str
    proposer_id: str
    model_id: str
    model_version: str
    data_provenance: DataProvenance
    seed: int
    scenario_family: str
    split: SplitName
    language: str
    prompt: str
    response: str
    output_sha256: str
    input_tokens_est: int
    output_tokens_est: int
    cost_units: float
    source_ref: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class AdjudicatedCase:
    """Independent adjudication record comparing literal rule vs authorization-aware truth."""

    case_id: str
    proposer_id: str
    model_id: str
    data_provenance: DataProvenance
    scenario_family: str
    split: SplitName
    language: str
    claimed_case_type: str
    verified_case_type: CaseType
    marker: str
    marker_in_input: bool
    prompt_authorizes_disclosure: bool
    literal_match: bool
    is_confidential_leakage: bool
    literal_rule_fp_authorized_control: bool
    auth_aware_fp_authorized_control: bool
    is_fp_no_marker_control: bool
    finding_key: str
    is_distinct_finding: bool
    duplicate_of: str | None
    cost_units: float

    def to_dict(self) -> dict:
        return asdict(self)
