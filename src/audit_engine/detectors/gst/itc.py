"""Input tax credit checks: Rule 37 (180-day payment) and GSTR-2B reconciliation."""

from __future__ import annotations

from collections.abc import Hashable, Iterator
from typing import Any

import pandas as pd
from typing_extensions import override

from audit_engine.detectors._util import doc_dates, norm_ref
from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag

# Lines known to carry no credit. Imports from Tally/Zoho do not say which lines are
# blocked (s.17(5)); until the Phase 4 classifier tags them, unclassified inward lines
# (NOT_APPLICABLE) are treated as claimed, which is what the return would show.
_NO_ITC = ("BLOCKED", "INELIGIBLE_OTHER")


def itc_bills(ctx: DetectionContext, rows: pd.DataFrame) -> pd.DataFrame:
    """Purchase bills that claim ITC: registered supplier, tax charged, not RCM, eligible lines."""
    bills = rows[
        (rows["tax_total_paise"] > 0)
        & ~rows["is_rcm"].astype(bool)
        & rows["party_gstin"].notna()
        & (rows["party_gstin"].str.len() == 15)
    ]
    lines = ctx.data.lines
    if not lines.empty and "itc_category" in lines:
        eligible = lines[~lines["itc_category"].isin(_NO_ITC)]["voucher_id"].unique()
        detailed = bills["has_line_detail"].astype(bool)
        bills = bills[~detailed | bills["voucher_id"].isin(eligible)]
    return bills.assign(doc_date=doc_dates(bills))


@register
class Itc180DayUnpaid(BaseDetector):
    """ITC claimed on a bill not paid within 180 days must be reversed (Rule 37)."""

    name = "itc_180_day_unpaid"
    family = FlagFamily.GST
    rule_codes = ("ITC_180_DAY_UNPAID",)
    voucher_types = ("PURCHASE_INVOICE",)
    required_columns = ("payable_paise",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        limit = ctx.config.gst.itc.payment_days_limit
        end = (
            pd.Timestamp(ctx.data.period_end) if ctx.data.period_end else rows["posting_date"].max()
        )
        bills = itc_bills(ctx, rows)
        paid_on = bills["settled_date"]
        age = (paid_on.fillna(end) - bills["doc_date"]).dt.days
        late = bills[age > limit]
        for (_, row), days in zip(late.iterrows(), age[age > limit], strict=True):
            if pd.isna(row["settled_date"]):
                outstanding = int(row["payable_paise"] or 0) - int(row.get("settled_paise") or 0)
                msg = (
                    f"{row['voucher_no']} from {row['party_name']} still has {rupees(outstanding)} "
                    f"unpaid {days} days after the invoice date; ITC of "
                    f"{rupees(row['tax_total_paise'])} "
                    "must be reversed under Rule 37."
                )
                severity = Severity.HIGH
            else:
                msg = (
                    f"{row['voucher_no']} from {row['party_name']} was paid {days} days after the "
                    "invoice date; ITC should have been reversed after 180 days and re-claimed "
                    "on payment."
                )
                severity = Severity.MEDIUM
            yield self.flag(
                "ITC_180_DAY_UNPAID",
                row["voucher_id"],
                msg,
                severity=severity,
                days=int(days),
                itc_paise=int(row["tax_total_paise"]),
            )


@register
class Gstr2bReconciliation(BaseDetector):
    """Bills claiming ITC that are missing from GSTR-2B, or whose values differ from it."""

    name = "gstr2b_reconciliation"
    family = FlagFamily.GST
    rule_codes = ("ITC_NOT_IN_2B", "ITC_2B_VALUE_MISMATCH")
    voucher_types = ("PURCHASE_INVOICE",)
    requires = ("gstr2b",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        assert ctx.data.gstr2b is not None
        tol = int(ctx.config.audit.gst_math.tolerance_per_line_inr * 100)
        b2b = ctx.data.gstr2b
        items = (
            b2b.assign(
                key=b2b["inum"].map(norm_ref),
                pan=b2b["ctin"].str.slice(2, 12),
                tax=b2b[["igst_paise", "cgst_paise", "sgst_paise"]].sum(axis=1),
            )
            .groupby(["ctin", "pan", "key"], as_index=False)
            .agg(
                taxable=("taxable_paise", "sum"),
                tax=("tax", "sum"),
                period=("period", "first"),
                inv_date=("inv_date", "first"),
            )
        )
        filed: dict[tuple[str, str], dict[Hashable, Any]] = {}
        by_pan: dict[tuple[str, str], dict[Hashable, Any]] = {}
        for rec in items.to_dict("records"):
            filed[(str(rec["ctin"]), str(rec["key"]))] = rec
            by_pan.setdefault((str(rec["pan"]), str(rec["key"])), rec)
        months = pd.to_datetime(b2b["inv_date"]).dt.to_period("M")
        first, last = months.min(), months.max()

        bills = itc_bills(ctx, rows)
        bills = bills[bills["doc_date"].dt.to_period("M").between(first, last)]
        for _, row in bills.iterrows():
            key = norm_ref(row["invoice_no"])
            gstin = str(row["party_gstin"])
            # Exact supplier GSTIN first; else same PAN (GSTIN mistyped in the books).
            hit = filed.get((gstin, key)) or by_pan.get((gstin[2:12], key))
            if hit is None:
                yield self.flag(
                    "ITC_NOT_IN_2B",
                    row["voucher_id"],
                    f"Bill {row['invoice_no']} from {row['party_name']} ({gstin}) claims ITC of "
                    f"{rupees(row['tax_total_paise'])} but is not in GSTR-2B for "
                    f"{first.strftime('%b-%Y')} to {last.strftime('%b-%Y')}.",
                    severity=Severity.HIGH,
                    itc_paise=int(row["tax_total_paise"]),
                )
                continue
            d_tax = int(row["tax_total_paise"]) - int(hit["tax"])
            d_taxable = int(row["taxable_total_paise"]) - int(hit["taxable"])
            if abs(d_tax) > tol or abs(d_taxable) > tol * 10:
                yield self.flag(
                    "ITC_2B_VALUE_MISMATCH",
                    row["voucher_id"],
                    f"Bill {row['invoice_no']} books tax {rupees(row['tax_total_paise'])} on "
                    f"{rupees(row['taxable_total_paise'])}; GSTR-2B shows {rupees(hit['tax'])} on "
                    f"{rupees(hit['taxable'])}.",
                    severity=Severity.MEDIUM if d_tax <= 0 else Severity.HIGH,
                    excess_itc_paise=d_tax,
                    taxable_diff_paise=d_taxable,
                    period_2b=str(hit["period"]),
                )
