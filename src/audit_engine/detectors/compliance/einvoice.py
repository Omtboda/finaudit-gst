"""E-invoicing: B2B and export documents without an IRN once the client crosses the limit."""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd
from typing_extensions import override

from audit_engine.detectors._util import doc_dates
from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag

_EXPORT_POS = "96"


@register
class EinvoiceMissingIrn(BaseDetector):
    """Outward B2B / export document with no IRN while e-invoicing applies to the client."""

    name = "einvoice_missing_irn"
    family = FlagFamily.COMPLIANCE
    rule_codes = ("EINVOICE_MISSING_IRN",)
    voucher_types = ("SALES_INVOICE", "CREDIT_NOTE", "DEBIT_NOTE")
    required_columns = ("irn",)

    @override
    def missing_inputs(self, ctx: DetectionContext, rows: pd.DataFrame) -> str | None:
        """Also needs the client's aggregate turnover."""
        if ctx.data.client.aggregate_turnover_inr is None:
            return "client profile has no aggregate turnover"
        return super().missing_inputs(ctx, rows)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.compliance.einvoice
        turnover = ctx.data.client.aggregate_turnover_inr
        assert turnover is not None
        out = rows[rows["direction"] == "OUTWARD"]
        b2b = out["party_gstin"].fillna("").str.len().eq(15) | out["place_of_supply"].eq(
            _EXPORT_POS
        )
        docs = out[b2b & (out["irn"].isna() | (out["irn"] == ""))]
        docs = docs.assign(doc_date=doc_dates(docs))
        for _, row in docs.iterrows():
            limit = cfg.threshold_on(row["doc_date"].date())
            if limit is None or turnover <= limit:
                continue
            yield self.flag(
                "EINVOICE_MISSING_IRN",
                row["voucher_id"],
                f"{row['voucher_no']} to {row['party_name']} ({rupees(row['amount_paise'])}) "
                "has no IRN; "
                f"e-invoicing applies above ₹{limit / 10**7:g} crore turnover, so the invoice "
                "is not "
                "valid without one.",
                severity=Severity.HIGH,
                limit_inr=int(limit),
            )
