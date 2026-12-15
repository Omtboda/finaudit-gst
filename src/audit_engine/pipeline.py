"""Run the detection stages for one client's prepared dataset."""

from __future__ import annotations

from collections.abc import Iterable

import pandas as pd

from audit_engine.config.models import AppConfig
from audit_engine.dataset import AuditDataset
from audit_engine.detectors.base import DetectionContext
from audit_engine.detectors.runner import DetectionResult, run_detectors
from audit_engine.reference import load_holidays


def detection_context(config: AppConfig, data: AuditDataset) -> DetectionContext:
    """Context with the client's national and state holidays for the data's years."""
    cal = config.audit.working_calendar
    dates = pd.to_datetime(data.vouchers["posting_date"]).dropna()
    years = range(dates.min().year, dates.max().year + 1) if not dates.empty else range(0)
    state = data.client.state_code if cal.state_holidays else None
    return DetectionContext(config, data, load_holidays(cal.holiday_sets, years, state))


def detect(
    config: AppConfig, data: AuditDataset, detectors: Iterable[str] | None = None
) -> DetectionResult:
    """Stage 3: run all (or the named) detectors for one client."""
    return run_detectors(detection_context(config, data), detectors)
