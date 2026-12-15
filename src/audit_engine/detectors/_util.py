"""Small helpers shared by detectors."""

from __future__ import annotations

import re

import pandas as pd

from audit_engine.domain.gstin import validate_gstin


def doc_dates(rows: pd.DataFrame) -> pd.Series:
    """Invoice date, else posting date, as timestamps."""
    return pd.to_datetime(rows["invoice_date"].fillna(rows["posting_date"]))


def posting_order(rows: pd.DataFrame) -> pd.DataFrame:
    """Rows in the order they were entered (date, time, id)."""
    return (
        rows.assign(_t=rows["posting_time"].fillna("00:00:00"))
        .sort_values(["posting_date", "_t", "voucher_id"])
        .drop(columns="_t")
    )


def norm_ref(value: object) -> str:
    """Upper-case reference without spaces."""
    return re.sub(r"\s+", "", str(value)).upper() if isinstance(value, str) else ""


def digits_core(value: str) -> str:
    """Digits of a reference without leading zeros: ``INV/0104`` -> ``104``."""
    return re.sub(r"\D", "", value).lstrip("0")


def refs_similar(a: str, b: str) -> bool:
    """Same document number written differently (``INV-104`` / ``INV/104`` / ``INV-104A``).

    Consecutive numbers (``INV-104`` vs ``INV-105``) are *not* similar: they are normally
    two genuine invoices.
    """
    if not a or not b or a == b:
        return False
    alnum_a, alnum_b = re.sub(r"[^A-Z0-9]", "", a), re.sub(r"[^A-Z0-9]", "", b)
    if alnum_a == alnum_b:
        return True
    short, long_ = sorted((alnum_a, alnum_b), key=len)
    if (
        short
        and len(long_) - len(short) <= 3
        and (long_.startswith(short) or long_.endswith(short))
    ):
        return True
    core_a, core_b = digits_core(a), digits_core(b)
    return (
        bool(core_a)
        and core_a == core_b
        and alnum_a.rstrip("0123456789") == alnum_b.rstrip("0123456789")
    )


def first_gl(lines: pd.DataFrame) -> pd.Series:
    """GL account of each voucher's first line, indexed by voucher_id."""
    return (
        lines.sort_values("line_no")
        .drop_duplicates("voucher_id")
        .set_index("voucher_id")["gl_account"]
    )


def valid_gstin(value: object) -> bool:
    """True for a structurally valid GSTIN."""
    return isinstance(value, str) and validate_gstin(value).is_valid


def party_pans(parties: pd.DataFrame) -> dict[str, str]:
    """PAN per party id, from the PAN column or the GSTIN."""
    out: dict[str, str] = {}
    for pid, pan, gstin in zip(
        parties["party_id"],
        parties.get("pan", pd.Series(dtype=str)),
        parties.get("gstin", pd.Series(dtype=str)),
        strict=False,
    ):
        if isinstance(pan, str) and pan:
            out[str(pid)] = pan
        elif isinstance(gstin, str) and len(gstin) == 15:
            out[str(pid)] = gstin[2:12]
    return out


def payment_of(payments: pd.DataFrame, bill: pd.Series, max_days: int = 45) -> pd.DataFrame:
    """Payments that look like the settlement of ``bill``.

    Same party cluster, posted on or up to ``max_days`` after the bill, for the bill's
    payable amount (net of TDS) within one rupee. Earliest first.
    """
    start = pd.Timestamp(bill["posting_date"])
    payable = bill.get("payable_paise")
    target = (
        int(payable) if payable is not None and pd.notna(payable) else int(bill["amount_paise"])
    )
    match = payments[
        (payments["party_cluster_id"] == bill["party_cluster_id"])
        & (payments["posting_date"] >= start)
        & (payments["posting_date"] <= start + pd.Timedelta(days=max_days))
        & ((payments["amount_paise"] - target).abs() <= 100)
    ]
    ordered: pd.DataFrame = match.sort_values("posting_date")
    return ordered
