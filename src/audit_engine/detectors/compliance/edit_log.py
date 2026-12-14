"""Audit trail: entries altered long after they were posted.

Rule 3(1) of the Companies (Accounts) Rules requires an edit log; edits months after
posting, after returns were filed, are what an auditor looks at.
"""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd
from typing_extensions import override

from audit_engine.detectors.base import BaseDetector, DetectionContext
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag


@register
class BackdatedAlteration(BaseDetector):
    """Voucher last altered more than N days after its posting date."""

    name = "backdated_alteration"
    family = FlagFamily.COMPLIANCE
    rule_codes = ("BACKDATED_ALTERATION",)
    required_columns = ("altered_at",)
    include_netted = True

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        limit = ctx.config.audit.compliance.edit_log.max_days_after_posting
        rows = rows[rows["altered_at"].notna()]
        posted = pd.to_datetime(rows["posting_date"]) + pd.to_timedelta(
            rows["posting_time"].fillna("00:00:00")
        )
        lag = (pd.to_datetime(rows["altered_at"]) - posted).dt.days
        hit = rows[lag > limit]
        for (_, row), days in zip(hit.iterrows(), lag[lag > limit], strict=True):
            yield self.flag(
                "BACKDATED_ALTERATION",
                row["voucher_id"],
                f"{row['voucher_no']} dated {row['posting_date']:%d-%b-%Y} was altered on "
                f"{row['altered_at']:%d-%b-%Y} ({days} days later), possibly after returns for "
                "that period were filed.",
                severity=Severity.HIGH if days > 90 else Severity.MEDIUM,
                days=int(days),
            )
