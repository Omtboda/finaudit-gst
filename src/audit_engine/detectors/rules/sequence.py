"""Voucher number gaps and out-of-sequence (backdated) documents, per series per FY."""

from __future__ import annotations

import re
from collections.abc import Iterator

import numpy as np
import pandas as pd
from typing_extensions import override

from audit_engine.detectors.base import BaseDetector, DetectionContext
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag

_REF_WINDOW = 5
_TRAILING = re.compile(r"^(.*?)(\d+)$")


def _split(no: str) -> tuple[str, int] | None:
    match = _TRAILING.match(no.strip())
    return (match.group(1), int(match.group(2))) if match else None


def _series(rows: pd.DataFrame) -> pd.DataFrame:
    parts = rows["voucher_no"].astype(str).map(_split)
    ok = parts.notna()
    rows = rows[ok].copy()
    rows["prefix"] = [p[0] for p in parts[ok]]
    rows["num"] = [p[1] for p in parts[ok]]
    rows["doc"] = pd.to_datetime(rows["posting_date"])  # own numbering follows posting order
    return rows


@register
class VoucherSequence(BaseDetector):
    """Missing numbers and documents dated before lower-numbered ones."""

    name = "voucher_sequence"
    family = FlagFamily.SEQUENCE
    rule_codes = ("VOUCHER_GAP", "BACKDATED_SEQUENCE")
    include_netted = True  # cancelled numbers still occupy the series
    max_gap_reported = 50

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        rows = _series(rows)
        # A prefix that already carries the year ("INV/2425/") defines the series by itself;
        # the fy column can differ for receipts, which carry the invoice's date.
        rows["series_fy"] = rows["fy"].where(~rows["prefix"].str.contains(r"\d"), "")
        for (vtype, prefix, fy), unsorted in rows.groupby(
            ["voucher_type", "prefix", "series_fy"], sort=False
        ):
            group = unsorted.sort_values("num")
            nums = group["num"].to_numpy()
            for i in range(1, len(group)):
                gap = int(nums[i] - nums[i - 1]) - 1
                if 0 < gap <= self.max_gap_reported:
                    row = group.iloc[i]
                    missing = f"{prefix}{nums[i - 1] + 1}" + (
                        f" to {prefix}{nums[i] - 1}" if gap > 1 else ""
                    )
                    yield self.flag(
                        "VOUCHER_GAP",
                        row["voucher_id"],
                        f"{gap} {str(vtype).replace('_', ' ').lower()} number(s) missing before "
                        f"{row['voucher_no']}{f' in FY {fy}' if fy else ''}: {missing}.",
                        severity=Severity.MEDIUM,
                        missing=gap,
                    )
            yield from self._backdated(group)

    def _backdated(self, group: pd.DataFrame) -> Iterator[Flag]:
        """Documents dated before the typical date of the numbers just below them.

        The reference is the median of the previous five dates, so one forward-dated
        document does not make every following number look backdated.
        """
        dates = group["doc"].astype("int64")
        ref = dates.rolling(_REF_WINDOW, min_periods=_REF_WINDOW).median().shift(1)
        back = np.flatnonzero((dates < ref).to_numpy())
        nums = group["num"].to_numpy()
        for i in (int(x) for x in back):
            row = group.iloc[i]
            below = np.flatnonzero((nums[:i] < nums[i]) & (dates.to_numpy()[:i] > dates.iloc[i]))
            prior = group.iloc[int(below[0])] if len(below) else group.iloc[i - 1]
            yield self.flag(
                "BACKDATED_SEQUENCE",
                row["voucher_id"],
                f"{row['voucher_no']} is dated {row['doc']:%d-%m-%Y}, earlier than the "
                "lower-numbered "
                f"{prior['voucher_no']} ({prior['doc']:%d-%m-%Y}).",
                severity=Severity.MEDIUM,
                related=[prior["voucher_id"]],
                days_earlier=int((prior["doc"] - row["doc"]).days),
            )
