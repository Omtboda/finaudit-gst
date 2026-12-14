"""Vendors with an unusually high share of round-thousand bills."""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd
from typing_extensions import override

from audit_engine.detectors.base import BaseDetector, DetectionContext
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import DetectorScope, FlagFamily, FlagTarget, Severity
from audit_engine.domain.flags import Flag


@register
class RoundNumbers(BaseDetector):
    """Share of bills whose taxable value or total is an exact multiple of ₹1,000 / ₹10,000."""

    name = "round_numbers"
    family = FlagFamily.STATISTICAL
    rule_codes = ("ROUND_NUMBER_VENDOR",)
    scope = DetectorScope.NON_RECURRING
    voucher_types = ("PURCHASE_INVOICE",)
    required_columns = ("party_cluster_id",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.round_numbers
        step = min(cfg.multiples_inr) * 100
        is_round = (
            (rows["taxable_total_paise"] % step == 0) & (rows["taxable_total_paise"] > 0)
        ) | (rows["amount_paise"] % step == 0)
        rows = rows.assign(is_round=is_round)
        for party, group in rows.groupby("party_cluster_id", sort=False):
            if len(group) < cfg.min_invoices:
                continue
            ratio = float(group["is_round"].mean())
            if ratio < cfg.ratio_threshold:
                continue
            name = group["party_name"].iloc[0]
            yield self.flag(
                "ROUND_NUMBER_VENDOR",
                str(party),
                f"{ratio:.0%} of {len(group)} bills from {name} are exact multiples of "
                f"₹{step // 100:,} (expected about 0-2%).",
                severity=Severity.MEDIUM,
                target=FlagTarget.PARTY,
                ratio=round(ratio, 3),
                n=len(group),
            )
            for _, row in group[group["is_round"]].iterrows():
                yield self.flag(
                    "ROUND_NUMBER_VENDOR",
                    row["voucher_id"],
                    f"Round-sum bill from {name}, a vendor whose bills are {ratio:.0%} round "
                    "numbers.",
                    severity=Severity.LOW,
                    ratio=round(ratio, 3),
                )
