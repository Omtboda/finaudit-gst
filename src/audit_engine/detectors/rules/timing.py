"""Postings outside business hours, on weekly offs or on holidays."""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd
from typing_extensions import override

from audit_engine.detectors.base import BaseDetector, DetectionContext
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag

_DAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]


@register
class OffHours(BaseDetector):
    """Entry time outside the configured business hours."""

    name = "off_hours"
    family = FlagFamily.TIMING
    rule_codes = ("OFF_HOURS_POSTING",)
    required_columns = ("posting_time",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        hours = ctx.config.audit.working_calendar.business_hours
        t = rows["posting_time"].dropna()
        start, end = hours.start.isoformat(), hours.end.isoformat()
        late = t[(t < start) | (t > end)]
        for idx, value in zip(late.index, late, strict=True):
            row = rows.loc[idx]
            yield self.flag(
                "OFF_HOURS_POSTING",
                row["voucher_id"],
                f"{row['voucher_no']} was entered at {value[:5]}, outside business hours "
                f"({start[:5]}-{end[:5]}).",
                severity=Severity.LOW,
                time=value,
            )


@register
class NonWorkingDays(BaseDetector):
    """Posted on a weekly off or a holiday in the client's calendar."""

    name = "non_working_days"
    family = FlagFamily.TIMING
    rule_codes = ("HOLIDAY_POSTING",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        offs = {_DAYS.index(d) for d in ctx.config.audit.working_calendar.weekly_offs}
        dates = pd.to_datetime(rows["posting_date"])
        holiday = dates.dt.date.map(ctx.holidays)
        hit = dates.dt.day_of_week.isin(offs) | holiday.notna()
        for idx in rows.index[hit]:
            row = rows.loc[idx]
            day = dates[idx]
            why = holiday[idx] if isinstance(holiday[idx], str) else day.strftime("%A")
            yield self.flag(
                "HOLIDAY_POSTING",
                row["voucher_id"],
                f"{row['voucher_no']} was posted on {day:%d-%m-%Y} ({why}), a non-working day.",
                severity=Severity.LOW,
                day=why,
            )
