"""Checks inside recurring series (rent, AMC, retainers).

Recurring bills are routed away from the statistical detectors (they would look like
duplicates and skew Benford) and judged against their own history instead.
"""

from __future__ import annotations

from collections.abc import Iterator

import numpy as np
import pandas as pd
from typing_extensions import override

from audit_engine.detectors._util import doc_dates, payment_of
from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import DetectorScope, FlagFamily, Severity
from audit_engine.domain.flags import Flag

_ESCALATION_MAX = 0.10  # an April step up to 10% is treated as a contractual escalation
_MONTH = 30
_PAYMENT_TYPES = ("PAYMENT", "ADVANCE_PAID")


def _bills(rows: pd.DataFrame) -> pd.DataFrame:
    bills = rows[(rows["voucher_type"] == "PURCHASE_INVOICE") & rows["series_id"].notna()]
    return bills.assign(doc_date=doc_dates(bills)).sort_values(
        ["series_id", "doc_date", "voucher_id"]
    )


@register
class SeriesDoubleBilling(BaseDetector):
    """More than one bill in a series for the same month (or quarter)."""

    name = "recurring_double_billing"
    family = FlagFamily.RECURRING
    rule_codes = ("REC_DOUBLE_BILLING",)
    scope = DetectorScope.RECURRING
    required_columns = ("series_id",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        bills = _bills(rows)
        payments = rows[rows["voucher_type"].isin(_PAYMENT_TYPES)]
        for sid, series in bills.groupby("series_id", sort=False):
            freq = "Q" if series["series_cadence"].iloc[0] == "QUARTERLY" else "M"
            periods = series["doc_date"].dt.to_period(freq)
            for period, group in series.groupby(periods, sort=False):
                if len(group) < 2:
                    continue
                first = group.iloc[0]
                for _, extra in group.iloc[1:].iterrows():
                    yield self.flag(
                        "REC_DOUBLE_BILLING",
                        extra["voucher_id"],
                        f"Second {extra['party_name']} bill for {period} in a series that bills "
                        f"once per {'quarter' if freq == 'Q' else 'month'} "
                        f"({rupees(extra['taxable_total_paise'])}; first was "
                        f"{first['voucher_no']}).",
                        severity=Severity.HIGH,
                        related=(first["voucher_id"],),
                        series_id=str(sid),
                        period=str(period),
                    )
                    yield from self._payments_for(payments, extra, first)

    def _payments_for(
        self, payments: pd.DataFrame, extra: pd.Series, first: pd.Series
    ) -> Iterator[Flag]:
        """Payment of the extra bill."""
        for _, pay in payment_of(payments, extra, max_days=15).head(1).iterrows():
            yield self.flag(
                "REC_DOUBLE_BILLING",
                pay["voucher_id"],
                f"Payment of {rupees(pay['amount_paise'])} settles a second bill in the same "
                "period.",
                severity=Severity.HIGH,
                related=(extra["voucher_id"], first["voucher_id"]),
            )


@register
class SeriesAmountCreep(BaseDetector):
    """Bills drifting above the series baseline outside an April escalation."""

    name = "recurring_amount_creep"
    family = FlagFamily.RECURRING
    rule_codes = ("REC_AMOUNT_CREEP",)
    scope = DetectorScope.RECURRING
    required_columns = ("series_id",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.recurring
        limit = 1 + cfg.creep_threshold_pct / 100
        escalation_month = cfg.allow_annual_escalation_month
        for sid, all_bills in _bills(rows).groupby("series_id", sort=False):
            # one bill per period: extra bills are the double-billing detector's job
            freq = "Q" if all_bills["series_cadence"].iloc[0] == "QUARTERLY" else "M"
            series = all_bills[~all_bills["doc_date"].dt.to_period(freq).duplicated()]
            amounts = series["taxable_total_paise"].astype(float).to_numpy()
            if len(amounts) <= cfg.min_cycles:
                continue
            baseline = float(np.median(amounts[: cfg.min_cycles]))
            previous_ok = True
            for i in range(cfg.min_cycles, len(series)):
                row = series.iloc[i]
                amount = amounts[i]
                prev = amounts[i - 1]
                if (
                    previous_ok
                    and row["doc_date"].month == escalation_month
                    and prev > 0
                    and 0 < amount / prev - 1 <= _ESCALATION_MAX
                ):
                    baseline = amount  # contractual escalation re-anchors the baseline
                    continue
                if baseline > 0 and amount > baseline * limit:
                    pct = (amount / baseline - 1) * 100
                    previous_ok = False
                    yield self.flag(
                        "REC_AMOUNT_CREEP",
                        row["voucher_id"],
                        f"{row['party_name']} billed {rupees(amount)}, {pct:.1f}% above the series "
                        f"baseline of {rupees(baseline)} outside an annual escalation.",
                        severity=Severity.MEDIUM if pct < 20 else Severity.HIGH,
                        related=(series.iloc[i - 1]["voucher_id"],),
                        series_id=str(sid),
                        baseline_paise=int(baseline),
                        pct_above=round(pct, 1),
                    )
                else:
                    previous_ok = True


def usual_days(days: np.ndarray) -> tuple[int, float, float]:
    """Typical billing window of a series on a circular 30-day month.

    Returns the rotation, and the 25th and 75th percentiles of the rotated days, choosing
    the rotation with the tightest spread so that windows like "28th to 3rd" stay
    together.
    """
    best: tuple[float, int, float, float] | None = None
    for shift in range(_MONTH):
        rotated = (days - 1 - shift) % _MONTH
        q1, q3 = np.percentile(rotated, [25, 75])
        if best is None or q3 - q1 < best[0]:
            best = (float(q3 - q1), shift, float(q1), float(q3))
    assert best is not None
    return best[1], best[2], best[3]


@register
class SeriesDateDrift(BaseDetector):
    """Bills dated well outside the series' usual days of the month."""

    name = "recurring_date_drift"
    family = FlagFamily.RECURRING
    rule_codes = ("REC_DATE_DRIFT",)
    scope = DetectorScope.RECURRING
    required_columns = ("series_id",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.recurring
        slack = cfg.date_window_slack_days
        for sid, series in _bills(rows).groupby("series_id", sort=False):
            if len(series) <= cfg.min_cycles:
                continue
            days = series["doc_date"].dt.day.to_numpy()
            shift, q1, q3 = usual_days(days)
            rotated = (days - 1 - shift) % _MONTH
            reach = max(float(slack), 1.5 * (q3 - q1))
            centre, half = (q1 + q3) / 2, (q3 - q1) / 2
            offset = (rotated - centre + _MONTH / 2) % _MONTH - _MONTH / 2  # circular distance
            out = np.abs(offset) > half + reach
            lo, hi = (int(q1) + shift) % _MONTH + 1, (int(q3) + shift) % _MONTH + 1
            for pos in np.flatnonzero(out):
                row = series.iloc[pos]
                day = int(days[pos])
                yield self.flag(
                    "REC_DATE_DRIFT",
                    row["voucher_id"],
                    f"{row['party_name']} usually bills around days {lo}-{hi} of the month; "
                    "this bill "
                    f"is dated day {day}.",
                    severity=Severity.LOW,
                    series_id=str(sid),
                    day=day,
                    usual_from=lo,
                    usual_to=hi,
                )
