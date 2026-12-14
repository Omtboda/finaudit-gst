"""MSME payment terms: s.43B(h) with s.15 of the MSMED Act."""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd
from typing_extensions import override

from audit_engine.detectors._util import doc_dates
from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag

_COVERED = ("MICRO", "SMALL")  # medium enterprises are outside s.43B(h)


@register
class MsmeLatePayment(BaseDetector):
    """Bills from micro and small enterprises paid (or still unpaid) after 45 days."""

    name = "msme_late_payment"
    family = FlagFamily.COMPLIANCE
    rule_codes = ("MSME_LATE_PAYMENT",)
    voucher_types = ("PURCHASE_INVOICE",)
    required_columns = ("payable_paise",)
    requires = ("parties",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        days = ctx.config.audit.compliance.msme.payment_days
        parties = ctx.data.parties
        if "is_msme" not in parties:
            return
        msme = parties[
            parties["is_msme"].fillna(False).astype(bool) & parties["msme_category"].isin(_COVERED)
        ]
        ids = set(msme["party_id"])
        bills = rows[rows["party_id"].isin(ids) | rows["party_cluster_id"].isin(ids)]
        if bills.empty:
            return
        end = (
            pd.Timestamp(ctx.data.period_end) if ctx.data.period_end else rows["posting_date"].max()
        )
        bills = bills.assign(doc_date=doc_dates(bills))
        due = bills["doc_date"] + pd.Timedelta(days=days)
        paid = bills["settled_date"]
        late = (paid > due) | (paid.isna() & (end > due))
        for (_, row), due_on in zip(bills[late].iterrows(), due[late], strict=True):
            if pd.isna(row["settled_date"]):
                age = (end - row["doc_date"]).days
                msg = (
                    f"{row['party_name']} (MSME) bill {row['invoice_no']} for "
                    f"{rupees(row['payable_paise'] or row['amount_paise'])} is unpaid {age} days "
                    f"after invoice, past the {days}-day limit (due {due_on:%d-%b-%Y}). "
                    "The expense is deductible only when paid (s.43B(h))."
                )
            else:
                age = (row["settled_date"] - row["doc_date"]).days
                msg = (
                    f"{row['party_name']} (MSME) bill {row['invoice_no']} was paid {age} days "
                    "after "
                    f"invoice, past the {days}-day limit; interest under s.16 MSMED Act is due and "
                    "the deduction moves to the year of payment if it crosses a year end."
                )
            yield self.flag(
                "MSME_LATE_PAYMENT",
                row["voucher_id"],
                msg,
                severity=Severity.MEDIUM,
                days=int(age),
                limit_days=days,
            )
