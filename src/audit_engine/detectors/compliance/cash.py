"""Cash limits: s.40A(3) expense payments and s.269ST receipts."""

from __future__ import annotations

from collections.abc import Iterator
from typing import cast

import pandas as pd
from typing_extensions import override

from audit_engine.detectors._util import first_gl
from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag


def _payee(rows: pd.DataFrame) -> pd.Series:
    return rows["party_cluster_id"].fillna(rows["party_name"]).fillna("UNKNOWN")


@register
class CashPaymentLimit(BaseDetector):
    """Cash paid to one person in a day above ₹10,000 (₹35,000 for transporters)."""

    name = "cash_payment_limit"
    family = FlagFamily.COMPLIANCE
    rule_codes = ("CASH_PAYMENT_OVER_LIMIT",)
    voucher_types = ("PAYMENT", "ADVANCE_PAID")
    required_columns = ("payment_mode",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.compliance.cash
        cash = rows[rows["payment_mode"] == "CASH"]
        if cash.empty:
            return
        transporters = self._transporters(ctx, cfg.transporter_gl_keywords)
        cash = cash.assign(payee=_payee(cash))
        for (payee, day), group in cash.groupby(["payee", "posting_date"], sort=False):
            limit = (
                cfg.transporter_limit_per_day_inr
                if payee in transporters
                else cfg.expense_limit_per_day_inr
            )
            total = int(group["amount_paise"].sum())
            if total <= int(limit) * 100:
                continue
            ids = list(group["voucher_id"])
            split = f" in {len(ids)} payments" if len(ids) > 1 else ""
            for vid in ids:
                yield self.flag(
                    "CASH_PAYMENT_OVER_LIMIT",
                    vid,
                    f"{rupees(total)} paid in cash to {group['party_name'].iloc[0]} on "
                    f"{cast(pd.Timestamp, day):%d-%b-%Y}{split}; above the ₹{int(limit):,} a day "
                    "allowed by s.40A(3), so the expense is disallowed.",
                    severity=Severity.HIGH,
                    related=[x for x in ids if x != vid],
                    day_total_paise=total,
                    limit_inr=int(limit),
                )

    @staticmethod
    def _transporters(ctx: DetectionContext, keywords: tuple[str, ...]) -> set[str]:
        """Payees whose bills are booked to freight/transport heads."""
        if not keywords or ctx.data.lines.empty:
            return set()
        v = ctx.data.vouchers
        bills = v[v["voucher_type"] == "PURCHASE_INVOICE"]
        gl = bills["voucher_id"].map(first_gl(ctx.data.lines)).fillna("").str.lower()
        hit = gl.apply(lambda s: any(k in s for k in keywords))
        return set(_payee(bills[hit]))


@register
class CashReceiptLimit(BaseDetector):
    """Cash received from one person in a day of ₹2 lakh or more (s.269ST)."""

    name = "cash_receipt_limit"
    family = FlagFamily.COMPLIANCE
    rule_codes = ("CASH_RECEIPT_OVER_LIMIT",)
    voucher_types = ("RECEIPT",)
    required_columns = ("payment_mode",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        limit = int(ctx.config.audit.compliance.cash.receipt_limit_inr) * 100
        cash = rows[rows["payment_mode"] == "CASH"]
        cash = cash.assign(payer=_payee(cash))
        for (_, day), group in cash.groupby(["payer", "posting_date"], sort=False):
            total = int(group["amount_paise"].sum())
            if total < limit:
                continue
            ids = list(group["voucher_id"])
            for vid in ids:
                yield self.flag(
                    "CASH_RECEIPT_OVER_LIMIT",
                    vid,
                    f"{rupees(total)} received in cash from {group['party_name'].iloc[0]} on "
                    f"{cast(pd.Timestamp, day):%d-%b-%Y}; s.269ST bars cash receipts of ₹2 lakh "
                    "or more "
                    "(penalty equal to the amount under s.271DA).",
                    severity=Severity.HIGH,
                    related=[x for x in ids if x != vid],
                    day_total_paise=total,
                )
