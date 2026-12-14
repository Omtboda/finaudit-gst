"""Pair and exclude entries that cancel out, so corrections do not look like duplicates.

Adds ``is_netted``, ``netting_group`` and ``netting_reason`` to the voucher table:

* cancelled vouchers;
* contra entries (internal bank/cash transfers);
* journal pairs whose legs are exact opposites within ``window_days``;
* credit notes that cancel an invoice in full (same party, original invoice, amount).

Netted rows stay in the data; detectors skip them unless they opt in.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import pandas as pd

WINDOW_DAYS = 45


def apply_netting(
    vouchers: pd.DataFrame, lines: pd.DataFrame, window_days: int = WINDOW_DAYS
) -> pd.DataFrame:
    """Return ``vouchers`` with netting columns added."""
    out = vouchers.copy()
    group = pd.Series(pd.NA, index=out.index, dtype="string")
    reason = pd.Series(pd.NA, index=out.index, dtype="string")

    late_reason: dict[Any, str] = {}  # pairs found below, keyed by row label
    late_group: dict[Any, str] = {}
    cancelled = out["is_cancelled"].fillna(False).astype(bool)
    reason[cancelled] = "CANCELLED"
    group[cancelled] = "CXL-" + out.loc[cancelled, "voucher_id"]
    contra = out["voucher_type"] == "CONTRA"
    reason[contra & reason.isna()] = "CONTRA"
    group[contra & group.isna()] = "CTR-" + out.loc[contra, "voucher_id"]

    # Journal reversals: legs (gl, signed value) are exact opposites.
    journals = out[(out["voucher_type"] == "JOURNAL") & reason.isna()]
    legs = lines[lines["voucher_id"].isin(journals["voucher_id"])]
    signature: dict[str, tuple[tuple[str, int], ...]] = {
        str(vid): tuple(
            sorted(
                zip(g["gl_account"].astype(str), g["taxable_value_paise"].astype(int), strict=True)
            )
        )
        for vid, g in legs.groupby("voucher_id")
    }
    pending: dict[tuple[tuple[str, int], ...], list[tuple[pd.Timestamp, object, str]]] = (
        defaultdict(list)
    )
    for idx, row in journals.sort_values("posting_date").iterrows():
        vid = str(row["voucher_id"])
        sig = signature.get(vid)
        if not sig:
            continue
        opposite = tuple(sorted((gl, -v) for gl, v in sig))
        when = pd.Timestamp(row["posting_date"])
        match = next((m for m in pending[opposite] if (when - m[0]).days <= window_days), None)
        if match is not None:
            pending[opposite].remove(match)
            key = f"REV-{match[2]}"
            for i in (match[1], idx):
                late_reason[i] = "REVERSAL"
                late_group[i] = key
        else:
            pending[sig].append((when, idx, vid))

    # Credit notes that cancel the whole invoice.
    invoices = out[(out["voucher_type"] == "SALES_INVOICE") & reason.isna()]
    by_ref = {
        (str(p), str(n)): (i, a)
        for i, p, n, a in zip(
            invoices.index,
            invoices["party_cluster_id"],
            invoices["invoice_no"],
            invoices["amount_paise"],
            strict=True,
        )
    }
    notes = out[
        (out["voucher_type"] == "CREDIT_NOTE") & reason.isna() & out["original_invoice_no"].notna()
    ]
    for idx, row in notes.iterrows():
        hit = by_ref.get((str(row["party_cluster_id"]), str(row["original_invoice_no"])))
        if hit and abs(int(hit[1]) - abs(int(row["amount_paise"]))) <= 100:
            for i in (hit[0], idx):
                late_reason[i] = "CREDIT_NOTE_CANCELLATION"
                late_group[i] = f"CN-{row['voucher_id']}"

    reason = reason.fillna(pd.Series(late_reason, dtype="string").reindex(out.index))
    group = group.fillna(pd.Series(late_group, dtype="string").reindex(out.index))
    out["is_netted"] = reason.notna()
    out["netting_group"] = group
    out["netting_reason"] = reason
    return out
