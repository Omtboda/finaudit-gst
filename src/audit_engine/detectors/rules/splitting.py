"""Threshold splitting (structuring): clusters of bills just under an approval limit."""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd
from typing_extensions import override

from audit_engine.detectors._util import doc_dates
from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag


@register
class ThresholdSplitting(BaseDetector):
    """Several bills from one party within days, each just below an approval limit."""

    name = "threshold_splitting"
    family = FlagFamily.CONTROL
    rule_codes = ("THRESHOLD_SPLIT",)
    voucher_types = ("PURCHASE_INVOICE",)
    required_columns = ("party_cluster_id",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.threshold_splitting
        rows = rows.assign(doc=doc_dates(rows))
        for limit in ctx.config.audit.limit_values:
            hi = int(limit) * 100
            lo = int(hi * (1 - cfg.band_below_limit_pct / 100))
            band = rows[(rows["amount_paise"] >= lo) & (rows["amount_paise"] < hi)]
            for _, unsorted in band.groupby("party_cluster_id", sort=False):
                if len(unsorted) < cfg.min_invoices:
                    continue
                group = unsorted.sort_values("doc")
                dates = group["doc"].tolist()
                flagged: set[int] = set()
                for i in range(len(group)):
                    j = i
                    while j + 1 < len(group) and (dates[j + 1] - dates[i]).days <= cfg.window_days:
                        j += 1
                    if j - i + 1 >= cfg.min_invoices:
                        flagged.update(range(i, j + 1))
                members = group.iloc[sorted(flagged)]
                ids = members["voucher_id"].tolist()
                for _, row in members.iterrows():
                    yield self.flag(
                        "THRESHOLD_SPLIT",
                        row["voucher_id"],
                        f"{len(members)} bills from {row['party_name']} between "
                        f"{rupees(lo)} and {rupees(hi - 1)} within {cfg.window_days} days, just "
                        "under the "
                        f"{rupees(hi)} approval limit.",
                        severity=Severity.HIGH,
                        related=[x for x in ids if x != row["voucher_id"]],
                        limit_inr=hi // 100,
                        cluster_size=len(members),
                    )
