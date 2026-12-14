"""Run registered detectors for one client and collect flags."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field

import pandas as pd

from audit_engine.detectors.base import DetectionContext
from audit_engine.detectors.registry import all_detectors
from audit_engine.domain.flags import DetectorRun, Flag

log = logging.getLogger(__name__)

FLAG_COLUMNS = [
    "client_id",
    "rule_code",
    "detector",
    "family",
    "target",
    "target_id",
    "severity",
    "message",
    "evidence",
    "related_ids",
]


@dataclass
class DetectionResult:
    """Flags and a record of what ran."""

    client_id: str
    flags: list[Flag] = field(default_factory=list)
    runs: list[DetectorRun] = field(default_factory=list)

    def flags_frame(self) -> pd.DataFrame:
        """Flags as a table."""
        rows = [{"client_id": self.client_id, **f.model_dump(mode="json")} for f in self.flags]
        return pd.DataFrame(rows, columns=FLAG_COLUMNS)

    def runs_frame(self) -> pd.DataFrame:
        """Detector run log as a table."""
        return pd.DataFrame([r.model_dump() for r in self.runs])


def run_detectors(ctx: DetectionContext, names: Iterable[str] | None = None) -> DetectionResult:
    """Run detectors (all, or ``names``). A failing detector is recorded, not fatal."""
    registry = all_detectors()
    wanted = list(names) if names is not None else list(registry)
    unknown = set(wanted) - set(registry)
    if unknown:
        raise KeyError(f"unknown detectors {sorted(unknown)}")
    result = DetectionResult(ctx.data.client.client_id)
    for name in wanted:
        detector = registry[name]()
        rows = detector.select(ctx)
        reason = detector.missing_inputs(ctx, rows)
        if reason is not None:
            result.runs.append(
                DetectorRun(detector=name, ran=False, reason=reason, rows_in_scope=len(rows))
            )
            continue
        started = time.perf_counter()
        try:
            flags = list(detector.detect(ctx, rows))
        except Exception as exc:  # one broken detector must not sink the audit
            log.exception("detector %s failed", name)
            result.runs.append(
                DetectorRun(
                    detector=name, ran=False, reason=f"error: {exc}", rows_in_scope=len(rows)
                )
            )
            continue
        result.flags += flags
        result.runs.append(
            DetectorRun(
                detector=name,
                ran=True,
                rows_in_scope=len(rows),
                flags_raised=len(flags),
                reason=f"{time.perf_counter() - started:.2f}s",
            )
        )
    return result
