"""Internal controls: segregation of duties and approval limits."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pandas as pd
from typing_extensions import override

from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag

_APPROVED = ("PURCHASE_INVOICE", "PAYMENT", "ADVANCE_PAID", "JOURNAL", "CREDIT_NOTE", "DEBIT_NOTE")


@register
class SegregationOfDuties(BaseDetector):
    """The person who entered a voucher also approved it."""

    name = "segregation_of_duties"
    family = FlagFamily.CONTROL
    rule_codes = ("SOD_SAME_MAKER_APPROVER",)
    voucher_types = _APPROVED
    required_columns = ("created_by", "approved_by")

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        same = rows[rows["created_by"].notna() & (rows["created_by"] == rows["approved_by"])]
        for _, row in same.iterrows():
            yield self.flag(
                "SOD_SAME_MAKER_APPROVER",
                row["voucher_id"],
                f"{row['voucher_no']} ({rupees(row['amount_paise'])}) was entered and approved "
                "by the same "
                f"user, {row['created_by']}.",
                severity=Severity.HIGH,
                user=row["created_by"],
            )


@register
class ApprovalLimits(BaseDetector):
    """Approved by someone whose approval limit is below the amount."""

    name = "approval_limits"
    family = FlagFamily.CONTROL
    rule_codes = ("APPROVAL_LIMIT_BREACH",)
    voucher_types = _APPROVED
    required_columns = ("approved_by",)
    requires = ("employees",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        emp = ctx.data.employees.dropna(subset=["approval_limit"])
        limits = {
            str(e): Decimal(str(lim))
            for e, lim in zip(emp["employee_id"], emp["approval_limit"], strict=True)
        }
        for _, row in rows[rows["approved_by"].isin(list(limits))].iterrows():
            limit = limits[str(row["approved_by"])]
            amount = Decimal(abs(int(row["amount_paise"]))) / 100
            if amount >= limit:
                yield self.flag(
                    "APPROVAL_LIMIT_BREACH",
                    row["voucher_id"],
                    f"{row['voucher_no']} for {rupees(row['amount_paise'])} was approved by "
                    f"{row['approved_by']}, whose limit is below ₹{limit:,.0f}.",
                    severity=Severity.HIGH,
                    approver=row["approved_by"],
                    limit_inr=float(limit),
                )
