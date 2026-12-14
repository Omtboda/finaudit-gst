"""What the synthetic company buys and sells.

Rates are illustrative: each item carries its rate before and after GST 2.0
(22-Sep-2025) so generated data straddles the change. Amount parameters are for a
log-normal over rupees, which gives Benford-conforming leading digits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import log

from audit_engine.domain.enums import ItcCategory, SupplyType

GST2_START = date(2025, 9, 22)


@dataclass(frozen=True, slots=True)
class Item:
    """A purchase or sales category."""

    code: str
    gl_account: str
    hsn_sac: str
    description: str
    rate_v1: Decimal
    rate_v2: Decimal
    mu: float  # log of the median amount in rupees
    sigma: float
    yearly_per_party: float  # mean invoices per party per year
    itc: ItcCategory = ItcCategory.NOT_APPLICABLE
    supply_type: SupplyType = SupplyType.TAXABLE
    rcm_code: str | None = None
    vendor_registered_share: float = 0.9

    def rate_on(self, d: date) -> Decimal:
        """Applicable rate on ``d``."""
        return self.rate_v2 if d >= GST2_START else self.rate_v1


def _d(x: str) -> Decimal:
    return Decimal(x)


PURCHASE_ITEMS: tuple[Item, ...] = (
    Item(
        "RAW_STEEL",
        "Purchase - Raw Material",
        "7208",
        "HR steel coils",
        _d("18"),
        _d("18"),
        log(90_000),
        1.15,
        22,
        ItcCategory.INPUTS,
    ),
    Item(
        "CEMENT",
        "Purchase - Raw Material",
        "2523",
        "Portland cement",
        _d("28"),
        _d("18"),
        log(60_000),
        0.9,
        8,
        ItcCategory.INPUTS,
    ),
    Item(
        "PACKING",
        "Purchase - Packing Material",
        "4819",
        "Corrugated cartons",
        _d("12"),
        _d("5"),
        log(18_000),
        1.0,
        14,
        ItcCategory.INPUTS,
    ),
    Item(
        "CONSUMABLES",
        "Consumables",
        "8467",
        "Hand tools and spares",
        _d("18"),
        _d("18"),
        log(7_000),
        1.1,
        12,
        ItcCategory.INPUTS,
    ),
    Item(
        "IT_SERVICES",
        "IT Services",
        "998313",
        "IT support services",
        _d("18"),
        _d("18"),
        log(35_000),
        0.9,
        6,
        ItcCategory.INPUT_SERVICES,
    ),
    Item(
        "PROFESSIONAL",
        "Professional Fees",
        "998221",
        "Accounting and consulting",
        _d("18"),
        _d("18"),
        log(45_000),
        0.8,
        4,
        ItcCategory.INPUT_SERVICES,
    ),
    Item(
        "LEGAL",
        "Legal Fees",
        "998212",
        "Legal advisory",
        _d("18"),
        _d("18"),
        log(30_000),
        0.8,
        3,
        ItcCategory.INPUT_SERVICES,
        rcm_code="LEGAL",
        vendor_registered_share=0.3,
    ),
    Item(
        "FREIGHT",
        "Freight Inward",
        "996511",
        "Road transport of goods (GTA)",
        _d("5"),
        _d("5"),
        log(9_000),
        0.9,
        18,
        ItcCategory.INPUT_SERVICES,
        rcm_code="GTA",
        vendor_registered_share=0.7,
    ),
    Item(
        "CANTEEN",
        "Staff Welfare - Canteen",
        "996331",
        "Canteen and catering",
        _d("5"),
        _d("5"),
        log(25_000),
        0.6,
        10,
        ItcCategory.BLOCKED,
    ),
    Item(
        "REPAIRS",
        "Repairs & Maintenance",
        "998719",
        "Machinery repair",
        _d("18"),
        _d("18"),
        log(15_000),
        1.1,
        6,
        ItcCategory.INPUT_SERVICES,
    ),
    Item(
        "POWER",
        "Power & Fuel",
        "2716",
        "Electricity",
        _d("0"),
        _d("0"),
        log(180_000),
        0.4,
        12,
        ItcCategory.NOT_APPLICABLE,
        supply_type=SupplyType.EXEMPT,
    ),
    Item(
        "MACHINERY",
        "Plant & Machinery",
        "8462",
        "Press machine",
        _d("18"),
        _d("18"),
        log(600_000),
        0.9,
        1,
        ItcCategory.CAPITAL_GOODS,
    ),
    Item(
        "MOTOR_CAR",
        "Vehicles - Motor Car",
        "8703",
        "Passenger car",
        _d("28"),
        _d("40"),
        log(2_200_000),
        0.3,
        0.3,
        ItcCategory.BLOCKED,
    ),
)

SALES_ITEMS: tuple[Item, ...] = (
    Item(
        "COMPONENTS",
        "Sales - Machined Components",
        "8483",
        "Transmission shafts",
        _d("18"),
        _d("18"),
        log(65_000),
        1.2,
        14,
    ),
    Item(
        "STRUCTURES",
        "Sales - Fabricated Structures",
        "7308",
        "Steel structures",
        _d("18"),
        _d("18"),
        log(250_000),
        1.0,
        4,
    ),
    Item("SCRAP", "Sales - Scrap", "7204", "Steel scrap", _d("18"), _d("18"), log(20_000), 0.9, 3),
    Item(
        "TRAINING",
        "Sales - Training Services",
        "999293",
        "Skill training (exempt)",
        _d("0"),
        _d("0"),
        log(12_000),
        0.6,
        2,
        supply_type=SupplyType.EXEMPT,
    ),
)


@dataclass(frozen=True, slots=True)
class RecurringTemplate:
    """A recurring expense series."""

    code: str
    item: Item
    period_days: int  # 30 monthly, 91 quarterly
    window: tuple[int, int]  # day-of-month posting window
    amount_range: tuple[int, int]
    april_escalation_pct: float = 0.0


RECURRING_TEMPLATES: tuple[RecurringTemplate, ...] = (
    RecurringTemplate(
        "RENT_OFFICE",
        Item(
            "RENT",
            "Rent - Office",
            "997212",
            "Office rent",
            _d("18"),
            _d("18"),
            0,
            0,
            0,
            ItcCategory.INPUT_SERVICES,
        ),
        30,
        (1, 5),
        (25_000, 300_000),
        april_escalation_pct=7.0,
    ),
    RecurringTemplate(
        "RENT_WAREHOUSE",
        Item(
            "RENT_WH",
            "Rent - Warehouse",
            "997212",
            "Warehouse rent",
            _d("18"),
            _d("18"),
            0,
            0,
            0,
            ItcCategory.INPUT_SERVICES,
        ),
        30,
        (1, 7),
        (40_000, 200_000),
        april_escalation_pct=5.0,
    ),
    RecurringTemplate(
        "SECURITY",
        Item(
            "SECURITY",
            "Security Services",
            "998525",
            "Manned guarding",
            _d("18"),
            _d("18"),
            0,
            0,
            0,
            ItcCategory.INPUT_SERVICES,
        ),
        30,
        (3, 8),
        (30_000, 120_000),
    ),
    RecurringTemplate(
        "INTERNET",
        Item(
            "INTERNET",
            "Telephone & Internet",
            "998422",
            "Leased line",
            _d("18"),
            _d("18"),
            0,
            0,
            0,
            ItcCategory.INPUT_SERVICES,
        ),
        30,
        (5, 10),
        (3_000, 25_000),
    ),
    RecurringTemplate(
        "AMC",
        Item(
            "AMC",
            "AMC Charges",
            "998713",
            "Annual maintenance (quarterly billing)",
            _d("18"),
            _d("18"),
            0,
            0,
            0,
            ItcCategory.INPUT_SERVICES,
        ),
        91,
        (1, 10),
        (20_000, 90_000),
    ),
    RecurringTemplate(
        "LEGAL_RETAINER",
        Item(
            "RETAINER",
            "Legal Fees",
            "998212",
            "Monthly legal retainer",
            _d("18"),
            _d("18"),
            0,
            0,
            0,
            ItcCategory.INPUT_SERVICES,
            rcm_code="LEGAL",
            vendor_registered_share=0.0,
        ),
        30,
        (1, 5),
        (25_000, 75_000),
    ),
)
