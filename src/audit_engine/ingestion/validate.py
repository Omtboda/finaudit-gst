"""Frame-level checks before analysis. Bad rows go to quarantine; mixing clients is fatal."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

GST_START = date(2017, 7, 1)
QUARANTINE_COLUMNS = ["source", "ref", "reason", "raw"]


class TenantMismatchError(ValueError):
    """Data for more than one client reached a single-client operation."""


def assert_single_client(client_id: str, *frames: pd.DataFrame | None) -> None:
    """Raise unless every non-empty frame holds only ``client_id`` rows."""
    for frame in frames:
        if frame is None or frame.empty or "client_id" not in frame.columns:
            continue
        found = set(frame["client_id"].dropna().unique())
        if found - {client_id}:
            raise TenantMismatchError(
                f"expected only client {client_id}, found {sorted(found - {client_id})}"
            )


def validate_frames(
    client_id: str, vouchers: pd.DataFrame, lines: pd.DataFrame, *, today: date | None = None
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Drop rows the engine cannot analyse and say why.

    Returns:
        Clean vouchers, their lines, and a quarantine table.

    """
    assert_single_client(client_id, vouchers, lines)
    today = today or date.today()
    reasons = pd.Series("", index=vouchers.index, dtype="string")
    dup = vouchers["voucher_id"].duplicated(keep="first")
    reasons[dup] = "duplicate voucher_id in upload"
    posting = pd.to_datetime(vouchers["posting_date"])
    reasons[posting.isna()] = "missing posting date"
    reasons[posting < pd.Timestamp(GST_START)] = "posting date before GST (1-Jul-2017)"
    reasons[posting > pd.Timestamp(today + timedelta(days=366))] = (
        "posting date more than a year ahead"
    )
    reasons[vouchers["amount_paise"].isna()] = "missing amount"
    bad = reasons != ""
    quarantine = pd.DataFrame(
        {
            "source": vouchers.loc[bad, "source"].astype("string"),
            "ref": vouchers.loc[bad, "voucher_id"].astype("string"),
            "reason": reasons[bad],
            "raw": vouchers.loc[bad, "voucher_no"].astype("string"),
        },
        columns=QUARANTINE_COLUMNS,
    )
    keep = vouchers.loc[~bad].copy()
    kept_lines = lines[lines["voucher_id"].isin(keep["voucher_id"])].copy()
    return keep, kept_lines, quarantine
