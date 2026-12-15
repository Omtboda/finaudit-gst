"""Two-track router: tag recurring expense series instead of deleting them.

A group ``(party cluster, GL of the first line)`` of purchase invoices is a series when,
after keeping one bill per period:

* at least ``min_cycles + 1`` bills exist,
* at least 70% of gaps fall in the monthly (25-35 day) or quarterly (85-95 day) band,
* at least 60% of consecutive amounts are within ``amount_tolerance_pct`` of each other.

The thresholds tolerate the anomalies Track A looks for (a double bill, a jump, a late
posting) so one bad month does not hide the series. Payments to a party whose bills are
all in one series are tagged with that series too.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from audit_engine.config.models import RecurringConfig
from audit_engine.ingestion.adapters._common import stable_id

GAP_SHARE = 0.7
AMOUNT_SHARE = 0.6


def _is_series(
    dates: pd.Series, amounts: pd.Series, band: tuple[int, int], cfg: RecurringConfig, period: str
) -> bool:
    frame = pd.DataFrame({"d": dates.to_numpy(), "a": amounts.to_numpy()}).sort_values("d")
    bucket = frame["d"].dt.to_period(period)
    firsts = frame.loc[~bucket.duplicated(keep="first")]
    if len(firsts) < cfg.min_cycles + 1:
        return False
    gaps = firsts["d"].diff().dt.days.dropna()
    in_band = ((gaps >= band[0]) & (gaps <= band[1])).mean()
    values = firsts["a"].astype(float).to_numpy()
    change = np.abs(np.diff(values)) / np.maximum(values[:-1], 1)
    stable = (change <= cfg.amount_tolerance_pct / 100).mean() if len(change) else 0.0
    return bool(in_band >= GAP_SHARE and stable >= AMOUNT_SHARE)


def tag_recurring(
    vouchers: pd.DataFrame, lines: pd.DataFrame, cfg: RecurringConfig
) -> pd.DataFrame:
    """Add ``is_recurring``, ``series_id`` and ``series_cadence`` columns."""
    out = vouchers.copy()
    out["is_recurring"] = False
    out["series_id"] = pd.Series(pd.NA, index=out.index, dtype="string")
    out["series_cadence"] = pd.Series(pd.NA, index=out.index, dtype="string")
    first_gl = (
        lines.sort_values("line_no")
        .drop_duplicates("voucher_id")
        .set_index("voucher_id")["gl_account"]
    )
    bills = out[
        (out["voucher_type"] == "PURCHASE_INVOICE")
        & ~out["is_netted"]
        & out["party_cluster_id"].notna()
    ]
    bills = bills.assign(
        gl=bills["voucher_id"].map(first_gl).fillna(""),
        doc_date=pd.to_datetime(bills["invoice_date"].fillna(bills["posting_date"])),
    )
    series_parties: dict[str, str] = {}
    for (party, gl), group in bills.groupby(["party_cluster_id", "gl"], sort=False):
        if len(group) < cfg.min_cycles + 1:
            continue
        cadence = None
        if _is_series(
            group["doc_date"], group["taxable_total_paise"], cfg.monthly_gap_days, cfg, "M"
        ):
            cadence = "MONTHLY"
        elif _is_series(
            group["doc_date"], group["taxable_total_paise"], cfg.quarterly_gap_days, cfg, "Q"
        ):
            cadence = "QUARTERLY"
        if cadence is None:
            continue
        sid = stable_id("SER", party, gl)
        out.loc[group.index, "is_recurring"] = True
        out.loc[group.index, "series_id"] = sid
        out.loc[group.index, "series_cadence"] = cadence
        party_bills = bills[bills["party_cluster_id"] == party]
        if len(group) >= 0.8 * len(party_bills):
            series_parties[str(party)] = sid
    pay = out["voucher_type"].isin(["PAYMENT", "ADVANCE_PAID"]) & out["party_cluster_id"].isin(
        list(series_parties)
    )
    out.loc[pay, "is_recurring"] = True
    out.loc[pay, "series_id"] = out.loc[pay, "party_cluster_id"].map(series_parties)
    out.loc[pay, "series_cadence"] = "PAYMENT"
    return out
