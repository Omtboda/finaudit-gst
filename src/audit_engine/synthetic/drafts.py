"""Mutable working records used while generating, converted to frozen models at the end.

Generation and anomaly injection need to tweak amounts, dates and approvers many
times; doing that on frozen Pydantic models would mean rebuilding them constantly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from audit_engine.domain.enums import (
    Direction,
    FlagTarget,
    ItcCategory,
    PaymentMode,
    SourceSystem,
    SupplyType,
    VoucherType,
)
from audit_engine.domain.models import Voucher, VoucherLine
from audit_engine.domain.money import from_paise, tax_on_paise
from audit_engine.domain.states import FOREIGN_POS

TaxMode = Literal["auto", "force_igst", "force_split"]

_NO_TAX = {SupplyType.EXEMPT, SupplyType.NIL_RATED, SupplyType.NON_GST}
_WITHOUT_PAYMENT = {SupplyType.EXPORT_WITHOUT_PAYMENT, SupplyType.SEZ_WITHOUT_PAYMENT}


@dataclass
class LineSpec:
    """Inputs for one voucher line; tax is derived when the draft is finalised."""

    gl_account: str
    hsn_sac: str | None
    description: str | None
    supply_type: SupplyType
    itc_category: ItcCategory
    taxable_paise: int
    rate: Decimal
    tax_mode: TaxMode = "auto"
    tax_error_factor: Decimal = Decimal(1)


@dataclass
class ComputedLine:
    """Tax figures for one line, in paise."""

    spec: LineSpec
    cgst: int
    sgst: int
    igst: int

    @property
    def total(self) -> int:
        """Taxable value plus tax."""
        return self.spec.taxable_paise + self.cgst + self.sgst + self.igst


@dataclass
class Draft:
    """A voucher under construction."""

    voucher_id: str
    voucher_type: VoucherType
    direction: Direction
    series: str
    posting_date: date
    posting_time: time | None = None
    party_id: str | None = None
    party_name: str | None = None
    party_gstin: str | None = None
    party_state: str | None = None
    place_of_supply: str | None = None
    invoice_no: str | None = None
    invoice_date: date | None = None
    is_rcm: bool = False
    is_reversal: bool = False
    lines: list[LineSpec] = field(default_factory=list)
    amount_paise: int | None = None
    bank_account: str | None = None
    original_invoice_no: str | None = None
    original_invoice_date: date | None = None
    created_by: str | None = None
    approved_by: str | None = None
    narration: str | None = None
    payment_mode: PaymentMode | None = None
    tds_section: str | None = None
    tds_paise: int | None = None
    irn: str | None = None
    altered_at: datetime | None = None
    voucher_no: str = ""
    link_id: str | None = None
    deleted: bool = False

    @property
    def doc_date(self) -> date:
        """Invoice date when known, else posting date."""
        return self.invoice_date or self.posting_date


def compute_lines(
    draft: Draft, company_state: str, *, as_filed: bool = False
) -> list[ComputedLine]:
    """Derive CGST/SGST/IGST for each line.

    The supplier's state is the party's for inward documents and the company's for
    outward ones; the supply is inter-state when that differs from the place of supply.

    Args:
        draft: the voucher.
        company_state: the company's GSTIN state code.
        as_filed: ignore injected errors and return what a correct supplier would file
            (used for GSTR-2B output).

    """
    supplier_state = draft.party_state if draft.direction is Direction.INWARD else company_state
    pos = draft.place_of_supply or company_state
    result = []
    for spec in draft.lines:
        if spec.supply_type in _NO_TAX or spec.supply_type in _WITHOUT_PAYMENT:
            result.append(ComputedLine(spec, 0, 0, 0))
            continue
        inter = spec.supply_type.is_zero_rated or pos == FOREIGN_POS or pos != supplier_state
        mode = "auto" if as_filed else spec.tax_mode
        if mode == "force_igst":
            inter = True
        elif mode == "force_split":
            inter = False
        factor = Decimal(1) if as_filed else spec.tax_error_factor
        if inter:
            igst = tax_on_paise(spec.taxable_paise, spec.rate * factor)
            result.append(ComputedLine(spec, 0, 0, igst))
        else:
            half = tax_on_paise(spec.taxable_paise, spec.rate * factor / 2)
            result.append(ComputedLine(spec, half, half, 0))
    return result


def draft_amount(draft: Draft, company_state: str) -> int:
    """Payable/receivable amount in paise.

    Under reverse charge the supplier bills only the taxable value; the tax on the
    lines is the recipient's self-assessed liability.
    """
    if draft.amount_paise is not None:
        return draft.amount_paise
    lines = compute_lines(draft, company_state)
    if draft.is_rcm:
        return sum(x.spec.taxable_paise for x in lines)
    return sum(x.total for x in lines)


def to_voucher(draft: Draft, client_id: str, company_gstin: str, company_state: str) -> Voucher:
    """Freeze a draft into a validated :class:`Voucher`."""
    lines = tuple(
        VoucherLine(
            line_no=i,
            gl_account=c.spec.gl_account,
            hsn_sac=c.spec.hsn_sac,
            description=c.spec.description,
            supply_type=c.spec.supply_type,
            itc_category=c.spec.itc_category,
            taxable_value=from_paise(c.spec.taxable_paise),
            gst_rate=c.spec.rate,
            cgst=from_paise(c.cgst),
            sgst=from_paise(c.sgst),
            igst=from_paise(c.igst),
        )
        for i, c in enumerate(compute_lines(draft, company_state), start=1)
    )
    return Voucher(
        client_id=client_id,
        voucher_id=draft.voucher_id,
        source=SourceSystem.SYNTHETIC,
        company_gstin=company_gstin,
        voucher_type=draft.voucher_type,
        direction=draft.direction,
        voucher_no=draft.voucher_no,
        posting_date=draft.posting_date,
        posting_time=draft.posting_time,
        invoice_no=draft.invoice_no,
        invoice_date=draft.invoice_date,
        party_id=draft.party_id,
        party_name=draft.party_name,
        party_gstin=draft.party_gstin,
        place_of_supply=draft.place_of_supply,
        is_rcm=draft.is_rcm,
        is_reversal=draft.is_reversal,
        amount=from_paise(draft_amount(draft, company_state)),
        payment_mode=draft.payment_mode,
        tds_section=draft.tds_section,
        tds_amount=None if draft.tds_paise is None else from_paise(draft.tds_paise),
        irn=draft.irn,
        altered_at=draft.altered_at,
        bank_account=draft.bank_account,
        original_invoice_no=draft.original_invoice_no,
        original_invoice_date=draft.original_invoice_date,
        created_by=draft.created_by,
        approved_by=draft.approved_by,
        narration=draft.narration,
        lines=lines,
    )


class LabelKind(StrEnum):
    """Ground-truth label category."""

    ANOMALY = "ANOMALY"
    LEGIT_EDGE = "LEGIT_EDGE"


#: Rule codes a detector suite is expected to raise for each injected anomaly type.
EXPECTED_RULES: dict[str, tuple[str, ...]] = {
    "EXACT_DUPLICATE": ("DUP_EXACT",),
    "EXACT_DUPLICATE_PAYMENT": ("DUP_EXACT",),
    "FUZZY_DUPLICATE": ("DUP_FUZZY", "SSD_SAME_VENDOR_DIFF_INVOICE"),
    "SHARED_BANK_VENDOR": ("SSD_DIFF_VENDOR_SAME_BANK",),
    "THRESHOLD_SPLIT": ("THRESHOLD_SPLIT",),
    "ROUND_NUMBER_VENDOR": ("ROUND_NUMBER_VENDOR",),
    "GHOST_VENDOR": ("GRAPH_EMPLOYEE_VENDOR_LINK",),
    "APPROVAL_COLLUSION": ("GRAPH_APPROVAL_COLLUSION",),
    "SOD_VIOLATION": ("SOD_SAME_MAKER_APPROVER",),
    "APPROVAL_LIMIT_BREACH": ("APPROVAL_LIMIT_BREACH",),
    "GST_SPLIT_ERROR": ("GST_SPLIT_MISMATCH",),
    "GST_RATE_ERROR": ("GST_RATE_NOT_IN_SLAB",),
    "GST_AMOUNT_ERROR": ("GST_TAX_AMOUNT_MISMATCH",),
    "INVALID_GSTIN": ("GSTIN_INVALID",),
    "BACKDATED_SEQUENCE": ("BACKDATED_SEQUENCE",),
    "VOUCHER_GAP": ("VOUCHER_GAP",),
    "OFF_HOURS_POSTING": ("OFF_HOURS_POSTING", "HOLIDAY_POSTING"),
    "RSF_OUTLIER": ("RSF_OUTLIER", "MODIFIED_Z_OUTLIER"),
    "FABRICATED_AMOUNTS": ("BENFORD_FIRST_DIGIT", "LAST_TWO_DIGITS"),
    "REC_AMOUNT_CREEP": ("REC_AMOUNT_CREEP",),
    "REC_DATE_DRIFT": ("REC_DATE_DRIFT",),
    "REC_DOUBLE_BILLING": ("REC_DOUBLE_BILLING", "DUP_FUZZY"),
    "MISSING_IN_2B": ("ITC_NOT_IN_2B",),
    "ITC_180_UNPAID": ("ITC_180_DAY_UNPAID",),
    "TDS_NOT_DEDUCTED": ("TDS_NOT_DEDUCTED",),
    "TDS_SHORT_DEDUCTED": ("TDS_SHORT_DEDUCTED",),
    "CASH_PAYMENT_OVER_LIMIT": ("CASH_PAYMENT_OVER_LIMIT",),
    "CASH_RECEIPT_OVER_LIMIT": ("CASH_RECEIPT_OVER_LIMIT",),
    "MSME_LATE_PAYMENT": ("MSME_LATE_PAYMENT",),
    "EINVOICE_MISSING_IRN": ("EINVOICE_MISSING_IRN",),
    "BACKDATED_ALTERATION": ("BACKDATED_ALTERATION",),
}


@dataclass(frozen=True)
class Label:
    """One ground-truth record. Kept in a separate file the engine never reads."""

    label: LabelKind
    kind: str
    target: FlagTarget
    target_id: str
    voucher_id: str | None = None
    related_ids: tuple[str, ...] = ()
    note: str = ""

    @property
    def expected_rules(self) -> tuple[str, ...]:
        """Rule codes expected to fire (empty for legitimate edge cases)."""
        return EXPECTED_RULES.get(self.kind, ()) if self.label is LabelKind.ANOMALY else ()
