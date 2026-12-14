"""GST arithmetic on invoice lines: tax type, rate, and tax amount.

Supplier state is the vendor's GSTIN state for inward documents and the client's own
state for outward documents. A supply is intra-state when that state equals the place
of supply; intra-state lines carry CGST + SGST (equal halves), inter-state lines IGST.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import numpy as np
import pandas as pd
from typing_extensions import override

from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag

_GST_DOCS = ("SALES_INVOICE", "PURCHASE_INVOICE", "CREDIT_NOTE", "DEBIT_NOTE")
_ZERO_RATED_POS = {"96", "97"}  # export / other territory: always IGST


def gst_lines(ctx: DetectionContext, rows: pd.DataFrame) -> pd.DataFrame:
    """Taxed lines of ``rows`` joined to their header, with supplier state and intra flag."""
    head = rows[rows["has_line_detail"].astype(bool)]
    lines = ctx.data.lines
    lines = lines[
        lines["voucher_id"].isin(head["voucher_id"])
        & (lines["gst_rate"] > 0)
        & (lines["supply_type"] == "TAXABLE")
    ]
    cols = [
        "voucher_id",
        "voucher_no",
        "voucher_type",
        "direction",
        "party_name",
        "party_gstin",
        "party_cluster_id",
        "place_of_supply",
        "invoice_date",
        "posting_date",
        "is_rcm",
        "original_invoice_date",
    ]
    merged = lines.merge(head[cols], on="voucher_id", how="inner")
    party_state = merged["party_gstin"].str.slice(0, 2)
    if not ctx.data.parties.empty and "state_code" in ctx.data.parties:
        # The party's own master record, not its cluster: a cluster can span states.
        by_party = (
            ctx.data.parties.dropna(subset=["state_code"])
            .drop_duplicates("party_id")
            .set_index("party_id")["state_code"]
        )
        party_ids = ctx.data.vouchers.set_index("voucher_id")["party_id"]
        party_state = party_state.fillna(merged["voucher_id"].map(party_ids).map(by_party))
    inward = merged["direction"] == "INWARD"
    supplier = party_state.where(inward, ctx.client_state)
    pos = merged["place_of_supply"].fillna(ctx.client_state)
    merged["supplier_state"] = supplier
    merged["intra"] = (supplier == pos) & ~pos.isin(_ZERO_RATED_POS)
    merged["doc_date"] = pd.to_datetime(merged["invoice_date"].fillna(merged["posting_date"]))
    # A credit/debit note carries the rate of the invoice it amends (s.34), so a note
    # issued after a rate change is judged by the original invoice's date.
    note = merged["voucher_type"].isin(("CREDIT_NOTE", "DEBIT_NOTE"))
    merged["rate_date"] = merged["doc_date"].where(
        ~note | merged["original_invoice_date"].isna(),
        pd.to_datetime(merged["original_invoice_date"]),
    )
    return merged[supplier.notna()]


@register
class GstTaxMath(BaseDetector):
    """Wrong tax type for the supply, a rate not in force, or tax not equal to value x rate."""

    name = "gst_tax_math"
    family = FlagFamily.GST
    rule_codes = ("GST_SPLIT_MISMATCH", "GST_RATE_NOT_IN_SLAB", "GST_TAX_AMOUNT_MISMATCH")
    voucher_types = _GST_DOCS
    requires = ("lines",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        tol = int(ctx.config.audit.gst_math.tolerance_per_line_inr * 100)
        gst = ctx.config.gst
        lines = gst_lines(ctx, rows)
        if lines.empty:
            return
        split_tax = lines["cgst_paise"] + lines["sgst_paise"]
        wrong_type = (lines["intra"] & (lines["igst_paise"] > 0)) | (
            ~lines["intra"] & (split_tax > 0)
        )
        unequal = (lines["cgst_paise"] - lines["sgst_paise"]).abs() > tol
        tax = split_tax + lines["igst_paise"]
        expected = (lines["taxable_value_paise"] * lines["gst_rate"] / 100).round()
        off = (tax - expected).abs()
        seen: set[tuple[str, str]] = set()

        def once(code: str, vid: str) -> bool:
            key = (code, vid)
            if key in seen:
                return False
            seen.add(key)
            return True

        for i in (int(x) for x in np.flatnonzero((wrong_type | unequal).to_numpy())):
            row = lines.iloc[i]
            if not once("GST_SPLIT_MISMATCH", row["voucher_id"]):
                continue
            if unequal.iloc[i] and not wrong_type.iloc[i]:
                msg = (
                    f"CGST ({rupees(row['cgst_paise'])}) and SGST ({rupees(row['sgst_paise'])}) "
                    "should be equal halves."
                )
            elif row["intra"]:
                msg = (
                    "IGST charged on an intra-state supply (supplier state "
                    f"{row['supplier_state']}, "
                    f"place of supply {row['place_of_supply'] or ctx.client_state})."
                )
            else:
                msg = (
                    f"CGST + SGST charged on an inter-state supply (supplier state "
                    f"{row['supplier_state']}, place of supply {row['place_of_supply']})."
                )
            yield self.flag(
                "GST_SPLIT_MISMATCH",
                row["voucher_id"],
                f"{row['voucher_no']}: {msg}",
                severity=Severity.HIGH,
                supplier_state=row["supplier_state"],
                place_of_supply=row["place_of_supply"],
            )

        valid_cache: dict[tuple[float, object], bool] = {}
        for i, (rate, d) in enumerate(
            zip(lines["gst_rate"], lines["rate_date"].dt.date, strict=True)
        ):
            key = (float(rate), d)
            if key not in valid_cache:
                try:
                    valid_cache[key] = gst.is_valid_rate(Decimal(str(rate)), d)
                except LookupError:
                    valid_cache[key] = True  # no schedule for the date: not this check's call
            if valid_cache[key]:
                continue
            row = lines.iloc[i]
            if not once("GST_RATE_NOT_IN_SLAB", row["voucher_id"]):
                continue
            yield self.flag(
                "GST_RATE_NOT_IN_SLAB",
                row["voucher_id"],
                f"{row['voucher_no']}: GST rate {rate:g}% is not a valid rate on {d:%d-%b-%Y} "
                f"({gst.schedule_on(d).name}).",
                severity=Severity.HIGH,
                rate=float(rate),
                doc_date=str(d),
            )

        for i in (int(x) for x in np.flatnonzero((off > tol).to_numpy())):
            row = lines.iloc[i]
            if not once("GST_TAX_AMOUNT_MISMATCH", row["voucher_id"]):
                continue
            yield self.flag(
                "GST_TAX_AMOUNT_MISMATCH",
                row["voucher_id"],
                f"{row['voucher_no']}: tax {rupees(tax.iloc[i])} on "
                f"{rupees(row['taxable_value_paise'])} "
                f"at {row['gst_rate']:g}% should be {rupees(int(expected.iloc[i]))}.",
                severity=Severity.MEDIUM,
                charged_paise=int(tax.iloc[i]),
                expected_paise=int(expected.iloc[i]),
            )
