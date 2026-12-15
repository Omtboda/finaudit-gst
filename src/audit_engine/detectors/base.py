"""Detector contract.

A detector declares *what* it needs and *which rows* it looks at; the runner enforces
both, so a detector never sees another client's data, netted rows (unless it asks), or
rows outside its recurring/non-recurring scope. Missing inputs mean "not run", reported
with a reason, never a silent pass.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, ClassVar

import pandas as pd

from audit_engine.config.models import AppConfig
from audit_engine.dataset import AuditDataset
from audit_engine.domain.enums import DetectorScope, FlagFamily, FlagTarget, Severity
from audit_engine.domain.flags import EvidenceValue, Flag


@dataclass
class DetectionContext:
    """Everything a detector may read for one client."""

    config: AppConfig
    data: AuditDataset
    holidays: dict[date, str] = field(default_factory=dict)

    @property
    def client_state(self) -> str:
        """State code of the client's registration."""
        return self.data.client.state_code


class BaseDetector(ABC):
    """Base class for all detectors. Subclasses set the class attributes and ``detect``."""

    name: ClassVar[str]
    family: ClassVar[FlagFamily]
    rule_codes: ClassVar[tuple[str, ...]]
    scope: ClassVar[DetectorScope] = DetectorScope.ALL
    voucher_types: ClassVar[tuple[str, ...] | None] = None
    required_columns: ClassVar[tuple[str, ...]] = ()
    requires: ClassVar[tuple[str, ...]] = ()  # "parties", "employees", "gstr2b", "lines"
    include_netted: ClassVar[bool] = False

    def missing_inputs(self, ctx: DetectionContext, rows: pd.DataFrame) -> str | None:
        """Why this detector cannot run, or ``None`` when it can."""
        data = ctx.data
        tables = {
            "parties": data.parties,
            "employees": data.employees,
            "gstr2b": data.gstr2b,
            "lines": data.lines,
        }
        for name in self.requires:
            table = tables.get(name)
            if table is None or table.empty:
                return f"no {name} data supplied"
        for col in self.required_columns:
            if col not in rows.columns or rows[col].isna().all():
                return f"source has no {col} values"
        return None

    def select(self, ctx: DetectionContext) -> pd.DataFrame:
        """Rows this detector looks at."""
        v = ctx.data.vouchers
        mask = pd.Series(True, index=v.index)
        if not self.include_netted:
            mask &= ~v["is_netted"].astype(bool)
        if self.scope is DetectorScope.RECURRING:
            mask &= v["is_recurring"].astype(bool)
        elif self.scope is DetectorScope.NON_RECURRING:
            mask &= ~v["is_recurring"].astype(bool)
        if self.voucher_types is not None:
            mask &= v["voucher_type"].isin(self.voucher_types)
        return v[mask]

    @abstractmethod
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterable[Flag]:
        """Yield flags for ``rows``."""

    # ------------------------------------------------------------------ helpers

    def flag(
        self,
        rule_code: str,
        target_id: str,
        message: str,
        *,
        severity: Severity = Severity.MEDIUM,
        target: FlagTarget = FlagTarget.VOUCHER,
        related: Iterable[str] = (),
        **evidence: Any,
    ) -> Flag:
        """Build a flag from this detector."""
        return Flag(
            rule_code=rule_code,
            detector=self.name,
            family=self.family,
            target=target,
            target_id=str(target_id),
            severity=severity,
            message=message,
            evidence={k: _evidence(v) for k, v in evidence.items()},
            related_ids=tuple(str(r) for r in related),
        )


def _evidence(value: Any) -> EvidenceValue:
    if value is None or isinstance(value, str | bool | int | float):
        return value
    if hasattr(value, "item"):
        return value.item()  # type: ignore[no-any-return]
    return str(value)


def rupees(paise: object) -> str:
    """Format paise as an Indian-grouped rupee string for messages."""
    from audit_engine.domain.money import format_inr, from_paise  # noqa: PLC0415

    return format_inr(from_paise(int(paise)))  # type: ignore[call-overload]
