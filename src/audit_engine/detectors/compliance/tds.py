"""TDS on purchase bills: not deducted, or deducted below the section rate.

Uses the same rule the books should follow: a section applies by expense head; tax is
due when a bill crosses the single-bill or monthly limit, or when the payee's running
total for the section in the financial year crosses the annual limit (from that bill
on). The rate depends on the payee's PAN (individual/HUF, others, or no PAN).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Hashable, Iterator
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pandas as pd
from typing_extensions import override

from audit_engine.config.models import TdsConfig, TdsSection
from audit_engine.detectors._util import doc_dates, first_gl, party_pans
from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import FlagFamily, Severity
from audit_engine.domain.flags import Flag
from audit_engine.domain.fy import fy_start_year

_INDIVIDUAL_PAN_TYPES = frozenset({"P", "H"})
_TOLERANCE_PAISE = 100


class _Row:
    """Attribute access to one record (keeps the loop below readable and typed)."""

    def __init__(self, rec: dict[Hashable, Any]) -> None:
        self._rec = rec

    def __getattr__(self, name: str) -> Any:
        return self._rec[name]


def tds_rate(cfg: TdsConfig, section: TdsSection, pan: str | None) -> Decimal:
    """Rate in percent for a payee with this PAN."""
    if not pan or len(pan) != 10:
        return cfg.no_pan_rate_pct
    return (
        section.rate_individual_pct if pan[3] in _INDIVIDUAL_PAN_TYPES else section.rate_other_pct
    )


def round_to_rupee(paise: Decimal) -> int:
    """Nearest rupee (s.288B), in paise."""
    return int((paise / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)) * 100


@register
class TdsDeduction(BaseDetector):
    """TDS due on a bill but not deducted, or deducted short."""

    name = "tds_deduction"
    family = FlagFamily.COMPLIANCE
    rule_codes = ("TDS_NOT_DEDUCTED", "TDS_SHORT_DEDUCTED")
    voucher_types = ("PURCHASE_INVOICE",)
    required_columns = ("tds_amount_paise",)
    requires = ("lines",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.compliance.tds
        pans = party_pans(ctx.data.parties) if not ctx.data.parties.empty else {}
        bills = rows.assign(
            doc_date=doc_dates(rows), gl=rows["voucher_id"].map(first_gl(ctx.data.lines)).fillna("")
        )
        bills = bills.sort_values(["doc_date", "voucher_id"])
        running: dict[tuple[str, str, int], Decimal] = defaultdict(Decimal)
        sections: dict[str, TdsSection | None] = {}
        for rec in bills.to_dict("records"):
            row = _Row(rec)
            gl = str(row.gl)
            if gl not in sections:
                sections[gl] = cfg.section_for(gl)
            section = sections[gl]
            if section is None:
                continue
            day = row.doc_date.date()
            rule = section.threshold_on(day)
            if rule is None:
                continue
            taxable = Decimal(int(row.taxable_total_paise))
            payee = str(row.party_cluster_id if pd.notna(row.party_cluster_id) else row.party_name)
            key = (payee, section.code, fy_start_year(day))
            running[key] += taxable
            due = (
                (rule.single_inr is not None and taxable > rule.single_inr * 100)
                or (rule.monthly_inr is not None and taxable > rule.monthly_inr * 100)
                or (rule.annual_inr is not None and running[key] > rule.annual_inr * 100)
            )
            if not due:
                continue
            pan = pans.get(str(row.party_id)) or (
                str(row.party_gstin)[2:12]
                if isinstance(row.party_gstin, str) and len(row.party_gstin) == 15
                else None
            )
            rate = tds_rate(cfg, section, pan)
            expected = round_to_rupee(taxable * rate / 100)
            actual = 0 if pd.isna(row.tds_amount_paise) else int(row.tds_amount_paise)
            why = (
                f"single bill above ₹{rule.single_inr:,}"
                if rule.single_inr and taxable > rule.single_inr * 100
                else f"bill above the ₹{rule.monthly_inr:,} monthly limit"
                if rule.monthly_inr and taxable > rule.monthly_inr * 100
                else f"FY total {rupees(int(running[key]))} above ₹{rule.annual_inr:,}"
            )
            if actual == 0:
                yield self.flag(
                    "TDS_NOT_DEDUCTED",
                    row.voucher_id,
                    f"{row.party_name}: no TDS deducted under {section.code} "
                    f"({section.description}); "
                    f"{why}, so {rupees(expected)} at {rate:g}% was due.",
                    severity=Severity.HIGH,
                    section=section.code,
                    expected_paise=expected,
                    rate_pct=float(rate),
                )
            elif actual < expected - _TOLERANCE_PAISE:
                yield self.flag(
                    "TDS_SHORT_DEDUCTED",
                    row.voucher_id,
                    f"{row.party_name}: TDS of {rupees(actual)} deducted under {section.code}, "
                    f"but {rupees(expected)} at {rate:g}% was due.",
                    severity=Severity.MEDIUM,
                    section=section.code,
                    expected_paise=expected,
                    actual_paise=actual,
                    rate_pct=float(rate),
                )
