"""Canonical domain models.

A voucher is a header plus one or more lines, because one Indian invoice can carry
several HSN codes and tax rates, and GSTR-1 is reported rate-wise per invoice.

These models check **types and shapes only**. Business problems (bad GSTIN checksum,
wrong tax split, duplicate invoices) are what detectors look for, so a voucher with
those problems must still load. Rows that cannot be parsed at all go to quarantine.
"""

from __future__ import annotations

import hashlib
from datetime import date, time
from decimal import Decimal
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from audit_engine.domain.enums import (
    Direction,
    ItcCategory,
    PartyKind,
    SourceSystem,
    SupplyType,
    VoucherType,
)
from audit_engine.domain.fy import financial_year
from audit_engine.domain.gstin import normalize_gstin, validate_gstin
from audit_engine.domain.money import parse_amount, round_paise
from audit_engine.domain.states import POS_CODES

Money = Annotated[Decimal, BeforeValidator(parse_amount)]
"""Rupee amount parsed from Indian ledger formats and kept as ``Decimal``."""


def _blank_to_none(value: object) -> object:
    if isinstance(value, str) and not value.strip():
        return None
    return value


OptStr = Annotated[str | None, BeforeValidator(_blank_to_none)]


class _Model(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        str_strip_whitespace=True,
        extra="forbid",
        use_enum_values=False,
    )


class Party(_Model):
    """A customer or vendor master record."""

    party_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    kind: PartyKind
    gstin: OptStr = None
    pan: OptStr = None
    state_code: str = Field(pattern=r"^\d{2}$")
    bank_account: OptStr = None
    ifsc: OptStr = None
    phone: OptStr = None
    address: OptStr = None
    email: OptStr = None

    @field_validator("gstin", "pan", "ifsc")
    @classmethod
    def _upper(cls, value: str | None) -> str | None:
        return normalize_gstin(value) if value else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_registered(self) -> bool:
        """Registered for GST, judged by a structurally valid GSTIN."""
        return validate_gstin(self.gstin).is_valid if self.gstin else False


class Employee(_Model):
    """An employee, used for segregation-of-duties and ghost-vendor checks."""

    employee_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    department: str
    role: str
    pan: OptStr = None
    bank_account: OptStr = None
    phone: OptStr = None
    address: OptStr = None
    approval_limit: Money | None = None


class VoucherLine(_Model):
    """One rate-wise line of a voucher."""

    line_no: int = Field(ge=1)
    gl_account: str
    hsn_sac: OptStr = None
    description: OptStr = None
    supply_type: SupplyType = SupplyType.TAXABLE
    itc_category: ItcCategory = ItcCategory.NOT_APPLICABLE
    taxable_value: Money
    gst_rate: Decimal = Field(ge=0, le=100)
    cgst: Money = Decimal(0)
    sgst: Money = Decimal(0)
    igst: Money = Decimal(0)
    cess: Money = Decimal(0)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def tax_total(self) -> Decimal:
        """CGST + SGST + IGST + cess."""
        return self.cgst + self.sgst + self.igst + self.cess

    @computed_field  # type: ignore[prop-decorator]
    @property
    def line_total(self) -> Decimal:
        """Taxable value plus all tax."""
        return self.taxable_value + self.tax_total


class Voucher(_Model):
    """A canonical voucher header with its lines."""

    voucher_id: str = Field(min_length=1)
    source: SourceSystem
    company_gstin: str
    voucher_type: VoucherType
    direction: Direction
    voucher_no: str = Field(min_length=1)
    posting_date: date
    posting_time: time | None = None
    invoice_no: OptStr = None
    invoice_date: date | None = None
    party_id: OptStr = None
    party_name: OptStr = None
    party_gstin: OptStr = None
    place_of_supply: str | None = None
    is_rcm: bool = False
    is_reversal: bool = False
    amount: Money
    bank_account: OptStr = None
    original_invoice_no: OptStr = None
    original_invoice_date: date | None = None
    created_by: OptStr = None
    approved_by: OptStr = None
    narration: OptStr = None
    lines: tuple[VoucherLine, ...] = ()

    @field_validator("company_gstin", "party_gstin")
    @classmethod
    def _norm_gstin(cls, value: str | None) -> str | None:
        return normalize_gstin(value) if value else None

    @field_validator("place_of_supply")
    @classmethod
    def _check_pos(cls, value: str | None) -> str | None:
        if value is None:
            return None
        code = value.strip().zfill(2)
        if code not in POS_CODES:
            raise ValueError(f"unknown place-of-supply code {value!r}")
        return code

    @model_validator(mode="after")
    def _check_shape(self) -> Self:
        gst_doc = self.voucher_type in {
            VoucherType.SALES_INVOICE,
            VoucherType.PURCHASE_INVOICE,
            VoucherType.CREDIT_NOTE,
            VoucherType.DEBIT_NOTE,
        }
        if gst_doc and not self.lines:
            raise ValueError(f"{self.voucher_type} needs at least one line")
        if gst_doc and self.direction is Direction.NONE:
            raise ValueError(f"{self.voucher_type} needs a direction")
        numbers = [line.line_no for line in self.lines]
        if len(numbers) != len(set(numbers)):
            raise ValueError("duplicate line numbers")
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def fy(self) -> str:
        """Financial year of the document date (invoice date, else posting date)."""
        return financial_year(self.invoice_date or self.posting_date)

    @property
    def taxable_total(self) -> Decimal:
        """Sum of line taxable values."""
        return round_paise(sum((x.taxable_value for x in self.lines), Decimal(0)))

    @property
    def tax_total(self) -> Decimal:
        """Sum of all line taxes."""
        return round_paise(sum((x.tax_total for x in self.lines), Decimal(0)))

    @property
    def txn_key(self) -> str:
        """Stable identity across re-uploads; see :func:`make_txn_key`."""
        return make_txn_key(
            company_gstin=self.company_gstin,
            voucher_type=self.voucher_type,
            voucher_no=self.voucher_no,
            fy=self.fy,
            party=self.party_gstin or self.party_id or self.party_name or "",
        )


def make_txn_key(
    *, company_gstin: str, voucher_type: str, voucher_no: str, fy: str, party: str
) -> str:
    """Hash that identifies the same voucher across uploads.

    Built only from business identifiers, never from row position or source file, so
    a CA's review decision survives a re-export from the ERP. Source system is left out
    on purpose: the same invoice loaded from Tally and from a GSTR-2B file should match.
    """
    parts = [
        normalize_gstin(company_gstin),
        str(voucher_type),
        voucher_no.strip().upper(),
        fy,
        party.strip().upper(),
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]
