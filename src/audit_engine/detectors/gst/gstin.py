"""GSTINs that fail the format or checksum test."""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd
from typing_extensions import override

from audit_engine.detectors._util import valid_gstin
from audit_engine.detectors.base import BaseDetector, DetectionContext
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, FlagTarget, Severity
from audit_engine.domain.flags import Flag
from audit_engine.domain.gstin import validate_gstin


@register
class InvalidGstin(BaseDetector):
    """Party GSTIN with a bad structure or checksum: ITC on these bills is at risk."""

    name = "gstin_invalid"
    family = FlagFamily.GST
    rule_codes = ("GSTIN_INVALID",)
    voucher_types = ("PURCHASE_INVOICE", "SALES_INVOICE", "DEBIT_NOTE", "CREDIT_NOTE")

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        has = rows[rows["party_gstin"].notna() & (rows["party_gstin"].str.len() > 0)]
        cache = {g: valid_gstin(g) for g in has["party_gstin"].unique()}
        bad = has[~has["party_gstin"].map(cache).astype(bool)]
        for gstin, group in bad.groupby("party_gstin", sort=False):
            reason = "; ".join(validate_gstin(str(gstin)).errors) or "invalid"
            party = group["party_cluster_id"].dropna()
            target = str(party.iloc[0]) if not party.empty else str(gstin)
            yield self.flag(
                "GSTIN_INVALID",
                target,
                f"{group['party_name'].iloc[0]} has GSTIN {gstin}, which is not valid ({reason}).",
                severity=Severity.HIGH,
                target=FlagTarget.PARTY,
                gstin=str(gstin),
                n=len(group),
            )
            for vid in group["voucher_id"]:
                yield self.flag(
                    "GSTIN_INVALID",
                    vid,
                    f"Document carries invalid GSTIN {gstin} ({reason}).",
                    severity=Severity.MEDIUM,
                    gstin=str(gstin),
                )
