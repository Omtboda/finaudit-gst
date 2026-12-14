"""The contract every detector returns.

A ``Flag`` carries enough evidence to explain itself without re-running the detector.
Weights are not stored here: the risk engine looks them up from config by
``rule_code``, so re-weighting never requires re-detection.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from audit_engine.domain.enums import FlagFamily, FlagTarget, Severity

EvidenceValue = str | int | float | bool | None


class Flag(BaseModel):
    """One finding from one detector."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule_code: str = Field(pattern=r"^[A-Z][A-Z0-9_]+$", description="e.g. DUP_EXACT")
    detector: str = Field(description="Registry name of the detector that raised it")
    family: FlagFamily
    target: FlagTarget
    target_id: str = Field(description="voucher_id, party_id or a group key")
    severity: Severity
    message: str = Field(min_length=1, description="Plain-English reason for an auditor")
    evidence: dict[str, EvidenceValue] = Field(default_factory=dict)
    related_ids: tuple[str, ...] = Field(
        default=(), description="Other vouchers involved, e.g. the earlier duplicate"
    )


class DetectorRun(BaseModel):
    """Record of whether a detector ran, so reports can say what was not checked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    detector: str
    ran: bool
    reason: str | None = None
    rows_in_scope: int = 0
    flags_raised: int = 0
