"""Pydantic models for every YAML config file. A typo or bad value fails on load."""

from __future__ import annotations

import itertools
from datetime import date, time
from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from audit_engine.domain.enums import SourceSystem, VoucherType

Weekday = Literal["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]


class _Cfg(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _Effective(_Cfg):
    effective_from: date
    effective_to: date | None = None

    def covers(self, d: date) -> bool:
        """True when ``d`` falls inside this item's effective window."""
        return self.effective_from <= d and (self.effective_to is None or d <= self.effective_to)


# ---------------------------------------------------------------- audit_rules.yaml


class ApprovalLimit(_Cfg):
    """Highest amount (exclusive) a role may approve; ``None`` means unlimited."""

    role: str
    max_inr: Decimal | None = Field(default=None, gt=0)


class BusinessHours(_Cfg):
    """Normal posting window."""

    start: time
    end: time


class WorkingCalendar(_Cfg):
    """Weekly offs and holiday sets used by timing checks."""

    weekly_offs: tuple[Weekday, ...] = ("SUNDAY",)
    business_hours: BusinessHours
    holiday_sets: tuple[str, ...] = ("national",)
    state_holidays: bool = True


class DuplicateConfig(_Cfg):
    """Exact and fuzzy duplicate settings."""

    fuzzy_window_days: int = Field(ge=0)
    invoice_similarity_min: int = Field(ge=0, le=100)
    amount_tolerance_inr: Decimal = Field(ge=0)


class SplittingConfig(_Cfg):
    """Threshold-splitting (structuring) settings."""

    band_below_limit_pct: float = Field(gt=0, lt=100)
    window_days: int = Field(gt=0)
    min_invoices: int = Field(ge=2)


class RoundNumberConfig(_Cfg):
    """Round-number ratio settings."""

    multiples_inr: tuple[int, ...]
    min_invoices: int = Field(ge=1)
    ratio_threshold: float = Field(gt=0, le=1)


class MadBands(_Cfg):
    """Nigrini MAD conformity thresholds for first-digit tests."""

    close: float
    acceptable: float
    marginal: float


class StatisticalConfig(_Cfg):
    """Digit-test and outlier settings."""

    min_n_first_digit: int = Field(ge=1)
    min_n_first_two: int = Field(ge=1)
    min_n_last_two: int = Field(ge=1)
    rsf_threshold: float = Field(gt=1)
    rsf_min_invoices: int = Field(ge=2)
    modified_z_threshold: float = Field(gt=0)
    mad_bands: MadBands


class RecurringConfig(_Cfg):
    """Recurring-series detection and Track A settings."""

    amount_tolerance_pct: float = Field(gt=0)
    monthly_gap_days: tuple[int, int]
    quarterly_gap_days: tuple[int, int]
    min_cycles: int = Field(ge=2)
    creep_threshold_pct: float = Field(gt=0)
    date_window_slack_days: int = Field(ge=0)
    allow_annual_escalation_month: int | None = Field(default=4, ge=1, le=12)


class GstMathConfig(_Cfg):
    """Tolerance for tax arithmetic."""

    tolerance_per_line_inr: Decimal = Field(ge=0)


class ScoringConfig(_Cfg):
    """Risk weights and alerting."""

    alert_threshold: float = Field(ge=0, le=100)
    weights: dict[str, float]
    population_flag_passdown: float = Field(ge=0, le=1)

    @field_validator("weights")
    @classmethod
    def _weights_in_unit_range(cls, value: dict[str, float]) -> dict[str, float]:
        bad = {k: v for k, v in value.items() if not 0 <= v < 1}
        if bad:
            raise ValueError(f"weights must be in [0, 1): {bad}")
        return value


class TdsThreshold(_Effective):
    """When deduction becomes due for one section."""

    single_inr: Decimal | None = None
    annual_inr: Decimal | None = None
    monthly_inr: Decimal | None = None


class TdsSection(_Cfg):
    """One TDS section and how to recognise expenses that fall under it."""

    code: str
    description: str
    gl_keywords: tuple[str, ...]
    rate_individual_pct: Decimal
    rate_other_pct: Decimal
    thresholds: tuple[TdsThreshold, ...]

    def threshold_on(self, d: date) -> TdsThreshold | None:
        """Threshold rule in force on ``d``."""
        return next((t for t in self.thresholds if t.covers(d)), None)

    def matches(self, gl_account: str) -> bool:
        """True when a GL name contains one of this section's keywords."""
        name = gl_account.lower()
        return any(k in name for k in self.gl_keywords)


class TdsConfig(_Cfg):
    """TDS rules."""

    no_pan_rate_pct: Decimal
    sections: tuple[TdsSection, ...]

    def section_for(self, gl_account: str) -> TdsSection | None:
        """First section whose keywords match the GL account."""
        return next((s for s in self.sections if s.matches(gl_account)), None)


class CashConfig(_Cfg):
    """Cash transaction limits."""

    expense_limit_per_day_inr: Decimal
    transporter_limit_per_day_inr: Decimal
    transporter_gl_keywords: tuple[str, ...] = ()
    receipt_limit_inr: Decimal


class MsmeConfig(_Cfg):
    """MSME payment terms."""

    payment_days: int = Field(gt=0)


class DatedAmount(_Effective):
    """A rupee amount with an effective window."""

    value: Decimal


class EinvoiceConfig(_Cfg):
    """E-invoicing applicability."""

    turnover_thresholds_inr: tuple[DatedAmount, ...]

    def threshold_on(self, d: date) -> Decimal | None:
        """Turnover above which e-invoicing applies on ``d``."""
        return next((t.value for t in self.turnover_thresholds_inr if t.covers(d)), None)


class EditLogConfig(_Cfg):
    """Audit-trail checks."""

    max_days_after_posting: int = Field(ge=0)


class ComplianceConfig(_Cfg):
    """Statutory compliance checks beyond GST."""

    tds: TdsConfig
    cash: CashConfig
    msme: MsmeConfig
    einvoice: EinvoiceConfig
    edit_log: EditLogConfig


class AuditRules(_Cfg):
    """Root of ``audit_rules.yaml``."""

    approval_limits: tuple[ApprovalLimit, ...]
    working_calendar: WorkingCalendar
    duplicates: DuplicateConfig
    threshold_splitting: SplittingConfig
    round_numbers: RoundNumberConfig
    statistical: StatisticalConfig
    recurring: RecurringConfig
    gst_math: GstMathConfig
    scoring: ScoringConfig
    compliance: ComplianceConfig

    @field_validator("approval_limits")
    @classmethod
    def _ascending(cls, value: tuple[ApprovalLimit, ...]) -> tuple[ApprovalLimit, ...]:
        if not value:
            raise ValueError("at least one approval limit is required")
        if any(x.max_inr is None for x in value[:-1]):
            raise ValueError("only the last approval limit may be unlimited")
        limits = [x.max_inr for x in value if x.max_inr is not None]
        if limits != sorted(limits):
            raise ValueError("approval_limits must be in ascending order")
        return value

    @property
    def limit_values(self) -> tuple[Decimal, ...]:
        """The finite limits, ascending. Threshold-splitting checks just below these."""
        return tuple(x.max_inr for x in self.approval_limits if x.max_inr is not None)

    def required_role(self, amount: Decimal) -> str:
        """Most junior role allowed to approve ``amount``."""
        for item in self.approval_limits:
            if item.max_inr is None or amount < item.max_inr:
                return item.role
        return self.approval_limits[-1].role


# ---------------------------------------------------------------- gst_rules.yaml


class RateSchedule(_Effective):
    """Valid GST rates for a date range."""

    name: str
    standard_rates: tuple[Decimal, ...]
    special_rates: tuple[Decimal, ...] = ()

    @property
    def all_rates(self) -> frozenset[Decimal]:
        """Standard and special rates together."""
        return frozenset(self.standard_rates) | frozenset(self.special_rates)


class DatedValue(_Effective):
    """A numeric threshold with an effective window."""

    value: Decimal


class ClaimDeadline(_Cfg):
    """Month/day after FY end by which ITC must be claimed."""

    month: int = Field(ge=1, le=12)
    day: int = Field(ge=1, le=31)


class ItcRules(_Cfg):
    """ITC timing rules."""

    payment_days_limit: int = Field(gt=0)
    claim_deadline: ClaimDeadline


class RcmCategory(_Cfg):
    """A reverse-charge category."""

    code: str
    description: str
    sac_prefixes: tuple[str, ...] = ()
    gl_keywords: tuple[str, ...] = ()
    effective_from: date | None = None
    requires_unregistered_supplier: bool = False


class BlockedItcCategory(_Cfg):
    """A Section 17(5) blocked-credit category."""

    code: str
    gl_keywords: tuple[str, ...] = ()
    hsn_prefixes: tuple[str, ...] = ()


class GstThresholds(_Cfg):
    """Dated thresholds."""

    b2cl_invoice_value_inr: tuple[DatedValue, ...]


class GstRules(_Cfg):
    """Root of ``gst_rules.yaml``."""

    rate_schedules: tuple[RateSchedule, ...]
    thresholds: GstThresholds
    itc: ItcRules
    rcm_categories: tuple[RcmCategory, ...]
    blocked_itc_categories: tuple[BlockedItcCategory, ...]

    @model_validator(mode="after")
    def _no_overlaps(self) -> Self:
        _check_windows("rate_schedules", self.rate_schedules)
        _check_windows("b2cl_invoice_value_inr", self.thresholds.b2cl_invoice_value_inr)
        return self

    def schedule_on(self, d: date) -> RateSchedule:
        """Rate schedule in force on ``d``.

        Raises:
            LookupError: if no schedule covers the date.

        """
        for schedule in self.rate_schedules:
            if schedule.covers(d):
                return schedule
        raise LookupError(f"no GST rate schedule covers {d}")

    def is_valid_rate(self, rate: Decimal, d: date) -> bool:
        """True when ``rate`` is a recognised rate on ``d``."""
        return Decimal(rate).normalize() in {r.normalize() for r in self.schedule_on(d).all_rates}

    def b2cl_limit_on(self, d: date) -> Decimal:
        """B2CL invoice-value threshold in force on ``d``."""
        for item in self.thresholds.b2cl_invoice_value_inr:
            if item.covers(d):
                return item.value
        raise LookupError(f"no B2CL threshold covers {d}")


def _check_windows(name: str, items: tuple[_Effective, ...]) -> None:
    ordered = sorted(items, key=lambda x: x.effective_from)
    for prev, nxt in itertools.pairwise(ordered):
        if prev.effective_to is None or prev.effective_to >= nxt.effective_from:
            raise ValueError(f"{name}: windows overlap at {nxt.effective_from}")


# ---------------------------------------------------------------- erp_mappings.yaml


class ErpProfile(_Cfg):
    """Column preset for one source format."""

    source: SourceSystem
    layout: Literal["double_entry", "line_items", "portal_json", "flat"]
    date_formats: tuple[str, ...]
    columns: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    voucher_type_map: dict[str, VoucherType] = Field(default_factory=dict)
    tax_ledger_patterns: dict[str, tuple[str, ...]] = Field(default_factory=dict)


class ErpMappings(_Cfg):
    """Root of ``erp_mappings.yaml``."""

    profiles: dict[str, ErpProfile]


class AppConfig(_Cfg):
    """All configuration, validated."""

    audit: AuditRules
    gst: GstRules
    erp: ErpMappings
