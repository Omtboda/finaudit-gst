"""Amount outliers per vendor: relative size factor and modified z-score."""

from __future__ import annotations

from collections.abc import Iterator

import numpy as np
import pandas as pd
from typing_extensions import override

from audit_engine.detectors._util import first_gl
from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import DetectorScope, FlagFamily, Severity
from audit_engine.domain.flags import Flag

_MIN_Z_GROUP = 8
_MAD_TO_SIGMA = 0.6745


@register
class RelativeSizeFactor(BaseDetector):
    """A vendor's largest bill many times its second largest."""

    name = "relative_size_factor"
    family = FlagFamily.STATISTICAL
    rule_codes = ("RSF_OUTLIER",)
    scope = DetectorScope.NON_RECURRING
    voucher_types = ("PURCHASE_INVOICE",)
    required_columns = ("party_cluster_id",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.statistical
        bills = rows[rows["taxable_total_paise"] > 0]
        for _, group in bills.groupby("party_cluster_id", sort=False):
            if len(group) < cfg.rsf_min_invoices:
                continue
            top = group.nlargest(2, "taxable_total_paise")
            largest, second = (int(x) for x in top["taxable_total_paise"])
            if second <= 0:
                continue
            rsf = largest / second
            if rsf <= cfg.rsf_threshold:
                continue
            row = top.iloc[0]
            yield self.flag(
                "RSF_OUTLIER",
                row["voucher_id"],
                f"{rupees(largest)} bill from {row['party_name']} is {rsf:.1f}x the vendor's next "
                f"largest ({rupees(second)}).",
                severity=Severity.HIGH if rsf > 2 * cfg.rsf_threshold else Severity.MEDIUM,
                related=(top.iloc[1]["voucher_id"],),
                rsf=round(rsf, 2),
                n=len(group),
            )


@register
class ModifiedZScore(BaseDetector):
    """Bills far above the vendor's usual amount for the same expense head (log scale).

    One-sided: an unusually small bill is rarely a risk and only adds noise.
    """

    name = "modified_z_score"
    family = FlagFamily.STATISTICAL
    rule_codes = ("MODIFIED_Z_OUTLIER",)
    scope = DetectorScope.NON_RECURRING
    voucher_types = ("PURCHASE_INVOICE",)
    required_columns = ("party_cluster_id",)
    requires = ("lines",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        threshold = ctx.config.audit.statistical.modified_z_threshold
        bills = rows[rows["taxable_total_paise"] > 0]
        bills = bills.assign(
            gl=bills["voucher_id"].map(first_gl(ctx.data.lines)).fillna(""),
            log_amt=np.log(bills["taxable_total_paise"].astype(float)),
        )
        for (_, gl), group in bills.groupby(["party_cluster_id", "gl"], sort=False):
            if len(group) < _MIN_Z_GROUP:
                continue
            x = group["log_amt"].to_numpy()
            median = float(np.median(x))
            mad = float(np.median(np.abs(x - median)))
            if mad == 0:
                continue
            z = _MAD_TO_SIGMA * (x - median) / mad
            for pos in np.flatnonzero(z > threshold):
                row = group.iloc[pos]
                usual = rupees(int(np.exp(median)))
                yield self.flag(
                    "MODIFIED_Z_OUTLIER",
                    row["voucher_id"],
                    f"{rupees(row['taxable_total_paise'])} bill from {row['party_name']} for "
                    f"{gl or 'this head'} "
                    f"is far above its usual {usual} (modified z {z[pos]:.1f}).",
                    severity=Severity.MEDIUM,
                    modified_z=round(float(z[pos]), 2),
                    n=len(group),
                )
