"""Enumerations shared across the engine.

All enums are ``StrEnum`` so they serialise to readable strings in Parquet, JSON
and the database without extra conversion.
"""

from enum import StrEnum


class SourceSystem(StrEnum):
    """Where a voucher was loaded from."""

    TALLY = "TALLY"
    ZOHO = "ZOHO"
    SAP = "SAP"
    GSTR2B = "GSTR2B"
    GENERIC = "GENERIC"
    SYNTHETIC = "SYNTHETIC"


class VoucherType(StrEnum):
    """Accounting document type.

    Payments and receipts are first-class because duplicate payments are one of the
    most common real frauds, and contra netting needs bank entries.
    """

    SALES_INVOICE = "SALES_INVOICE"
    PURCHASE_INVOICE = "PURCHASE_INVOICE"
    CREDIT_NOTE = "CREDIT_NOTE"
    DEBIT_NOTE = "DEBIT_NOTE"
    PAYMENT = "PAYMENT"
    RECEIPT = "RECEIPT"
    JOURNAL = "JOURNAL"
    CONTRA = "CONTRA"
    EXPENSE_CLAIM = "EXPENSE_CLAIM"
    ADVANCE_RECEIVED = "ADVANCE_RECEIVED"
    ADVANCE_PAID = "ADVANCE_PAID"


class Direction(StrEnum):
    """Which GST side a voucher sits on.

    A credit note can be outward (issued to a customer) or inward (received from a
    vendor), so the voucher type alone is not enough.
    """

    OUTWARD = "OUTWARD"
    INWARD = "INWARD"
    NONE = "NONE"


class SupplyType(StrEnum):
    """GST nature of a supply, per line."""

    TAXABLE = "TAXABLE"
    NIL_RATED = "NIL_RATED"
    EXEMPT = "EXEMPT"
    NON_GST = "NON_GST"
    EXPORT_WITH_PAYMENT = "EXPORT_WITH_PAYMENT"
    EXPORT_WITHOUT_PAYMENT = "EXPORT_WITHOUT_PAYMENT"
    SEZ_WITH_PAYMENT = "SEZ_WITH_PAYMENT"
    SEZ_WITHOUT_PAYMENT = "SEZ_WITHOUT_PAYMENT"
    DEEMED_EXPORT = "DEEMED_EXPORT"

    @property
    def is_zero_rated(self) -> bool:
        """Exports and SEZ supplies are zero-rated and always inter-state."""
        return self in {
            SupplyType.EXPORT_WITH_PAYMENT,
            SupplyType.EXPORT_WITHOUT_PAYMENT,
            SupplyType.SEZ_WITH_PAYMENT,
            SupplyType.SEZ_WITHOUT_PAYMENT,
        }


class PaymentMode(StrEnum):
    """How money moved. Cash limits (s.40A(3), s.269ST) apply only to ``CASH``."""

    BANK = "BANK"
    CASH = "CASH"
    CHEQUE = "CHEQUE"
    UPI = "UPI"
    OTHER = "OTHER"


class ItcCategory(StrEnum):
    """Input tax credit treatment for an inward line."""

    INPUTS = "INPUTS"
    INPUT_SERVICES = "INPUT_SERVICES"
    CAPITAL_GOODS = "CAPITAL_GOODS"
    BLOCKED = "BLOCKED"  # Section 17(5)
    INELIGIBLE_OTHER = "INELIGIBLE_OTHER"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class PartyKind(StrEnum):
    """Role of a counterparty."""

    CUSTOMER = "CUSTOMER"
    VENDOR = "VENDOR"
    BOTH = "BOTH"


class GstSection(StrEnum):
    """Return table a voucher line is reported in."""

    GSTR1_B2B = "GSTR1_B2B"
    GSTR1_B2CL = "GSTR1_B2CL"
    GSTR1_B2CS = "GSTR1_B2CS"
    GSTR1_CDNR = "GSTR1_CDNR"
    GSTR1_CDNUR = "GSTR1_CDNUR"
    GSTR1_EXP = "GSTR1_EXP"
    GSTR1_NIL = "GSTR1_NIL"
    GSTR1_AT = "GSTR1_AT"
    GSTR1_ATADJ = "GSTR1_ATADJ"
    GSTR3B_3_1_A = "GSTR3B_3_1_A"  # outward taxable (other than zero/nil/exempt)
    GSTR3B_3_1_B = "GSTR3B_3_1_B"  # outward zero-rated
    GSTR3B_3_1_C = "GSTR3B_3_1_C"  # other outward nil-rated / exempted
    GSTR3B_3_1_D = "GSTR3B_3_1_D"  # inward supplies liable to reverse charge
    GSTR3B_3_1_E = "GSTR3B_3_1_E"  # non-GST outward
    GSTR3B_4A_1 = "GSTR3B_4A_1"  # import of goods
    GSTR3B_4A_2 = "GSTR3B_4A_2"  # import of services
    GSTR3B_4A_3 = "GSTR3B_4A_3"  # inward liable to reverse charge
    GSTR3B_4A_4 = "GSTR3B_4A_4"  # inward from ISD
    GSTR3B_4A_5 = "GSTR3B_4A_5"  # all other ITC
    GSTR3B_4B_1 = "GSTR3B_4B_1"  # reversed: rules 38, 42, 43, s.17(5)
    GSTR3B_4B_2 = "GSTR3B_4B_2"  # reversed: others
    NOT_REPORTABLE = "NOT_REPORTABLE"


class Severity(StrEnum):
    """How serious a single flag is on its own."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class FlagFamily(StrEnum):
    """Group of related signals. Scoring takes the max within a family."""

    DUPLICATE = "DUPLICATE"
    CONTROL = "CONTROL"
    TIMING = "TIMING"
    SEQUENCE = "SEQUENCE"
    GST = "GST"
    STATISTICAL = "STATISTICAL"
    RECURRING = "RECURRING"
    GRAPH = "GRAPH"
    ML = "ML"
    COMPLIANCE = "COMPLIANCE"


class FlagTarget(StrEnum):
    """What a flag is about. Population tests flag a party or group, not a voucher."""

    VOUCHER = "VOUCHER"
    PARTY = "PARTY"
    GROUP = "GROUP"


class DetectorScope(StrEnum):
    """Which rows a detector runs on, relative to recurring-series tagging."""

    ALL = "ALL"
    RECURRING = "RECURRING"
    NON_RECURRING = "NON_RECURRING"


class FlagReviewStatus(StrEnum):
    """Auditor decision about one flag."""

    OPEN = "OPEN"
    CONFIRMED_ISSUE = "CONFIRMED_ISSUE"
    FALSE_POSITIVE = "FALSE_POSITIVE"
    WHITELISTED = "WHITELISTED"


class FilingStatus(StrEnum):
    """Whether a transaction may flow into a GST return export."""

    AUTO_CLEARED = "AUTO_CLEARED"  # never crossed the alert threshold
    CA_APPROVED = "CA_APPROVED"
    HELD = "HELD"  # blocks export until resolved
    EXCLUDED = "EXCLUDED"  # kept out of the return, reason mandatory
