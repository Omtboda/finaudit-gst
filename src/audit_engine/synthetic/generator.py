"""Seeded synthetic ledger for an Indian manufacturing company.

``generate_ledger`` builds masters, normal business activity across two financial
years (straddling GST 2.0), legitimate edge cases that look suspicious, and then
labelled anomalies for every detector. Ground truth is returned separately from the
ledger so the engine is never shown the answers.
"""

from __future__ import annotations

import bisect
import itertools
import random
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
from faker import Faker

from audit_engine.config.models import AppConfig
from audit_engine.domain.enums import (
    Direction,
    FlagTarget,
    ItcCategory,
    PartyKind,
    SupplyType,
    VoucherType,
)
from audit_engine.domain.fy import fy_short
from audit_engine.domain.models import Client, Employee, Party, Voucher
from audit_engine.domain.states import FOREIGN_POS
from audit_engine.reference import load_holidays
from audit_engine.synthetic import anomalies, compliance
from audit_engine.synthetic.catalog import (
    PURCHASE_ITEMS,
    RECURRING_TEMPLATES,
    SALES_ITEMS,
    Item,
    RecurringTemplate,
)
from audit_engine.synthetic.drafts import (
    Draft,
    Label,
    LabelKind,
    LineSpec,
    draft_amount,
    to_voucher,
)
from audit_engine.synthetic.masters import CustomerProfile, MasterFactory, Masters, VendorProfile

SERIES = {
    VoucherType.SALES_INVOICE: "INV",
    VoucherType.PURCHASE_INVOICE: "PUR",
    VoucherType.PAYMENT: "PAY",
    VoucherType.RECEIPT: "RCT",
    VoucherType.JOURNAL: "JV",
    VoucherType.CONTRA: "CTR",
    VoucherType.CREDIT_NOTE: "CN",
    VoucherType.DEBIT_NOTE: "DN",
    VoucherType.ADVANCE_PAID: "ADV",
}
_NEEDS_APPROVAL = {
    VoucherType.PURCHASE_INVOICE,
    VoucherType.PAYMENT,
    VoucherType.ADVANCE_PAID,
    VoucherType.JOURNAL,
    VoucherType.CREDIT_NOTE,
    VoucherType.DEBIT_NOTE,
}
_PURCHASE_WEIGHTS = {
    "RAW_STEEL": 14,
    "CEMENT": 4,
    "PACKING": 9,
    "CONSUMABLES": 12,
    "IT_SERVICES": 5,
    "PROFESSIONAL": 4,
    "LEGAL": 3,
    "FREIGHT": 10,
    "CANTEEN": 2,
    "REPAIRS": 6,
    "POWER": 1,
    "MACHINERY": 3,
    "MOTOR_CAR": 1,
}
_SALES_WEIGHTS = {"COMPONENTS": 10, "STRUCTURES": 3, "SCRAP": 2, "TRAINING": 1}


@dataclass
class RecurringSeries:
    """One generated recurring expense series."""

    template: RecurringTemplate
    vendor: VendorProfile
    invoice_ids: list[str] = field(default_factory=list)
    base_taxable_paise: int = 0


@dataclass
class SyntheticLedger:
    """Generator output: the ledger plus separate ground truth."""

    client: Client
    company_gstin: str
    company_state: str
    vouchers: list[Voucher]
    parties: list[Party]
    employees: list[Employee]
    labels: list[Label]
    gstr2b_excluded: frozenset[str]
    true_gstins: dict[str, str]
    manifest: dict[str, Any]


class Calendar:
    """Working-day sampler that respects weekly offs and holidays."""

    def __init__(
        self, start: date, end: date, holidays: dict[date, str], month_weights: dict[int, float]
    ) -> None:
        """Pre-compute working days between ``start`` and ``end`` inclusive."""
        self.start, self.end, self.holidays = start, end, holidays
        days = [start + timedelta(n) for n in range((end - start).days + 1)]
        self.working = [d for d in days if self.is_working(d)]
        weights = [month_weights.get(d.month, 1.0) for d in self.working]
        self._cum = list(itertools.accumulate(weights))

    def is_working(self, d: date) -> bool:
        """Not a Sunday and not a holiday."""
        return d.weekday() != 6 and d not in self.holidays

    def sample(self, rng: random.Random) -> date:
        """Random working day, weighted by month."""
        x = rng.random() * self._cum[-1]
        return self.working[bisect.bisect_left(self._cum, x)]

    def next_working(self, d: date) -> date:
        """``d`` or the next working day after it."""
        while not self.is_working(d):
            d += timedelta(1)
        return d


class LedgerGenerator:
    """Builds a :class:`SyntheticLedger`. Use :func:`generate_ledger`."""

    def __init__(
        self,
        config: AppConfig,
        client: Client,
        *,
        seed: int = 42,
        scale: float = 1.0,
        start: date = date(2024, 4, 1),
        end: date = date(2026, 3, 31),
        anomaly_rate: float = 0.025,
    ) -> None:
        """Set up RNGs, calendar and empty state."""
        self.cfg = config
        self.seed, self.scale, self.start, self.end = seed, scale, start, end
        self.anomaly_rate = anomaly_rate
        self.rng = random.Random(seed)
        self.np = np.random.default_rng(seed)
        self.fake = Faker("en_IN")
        self.fake.seed_instance(seed)
        self.client = client
        self.client_id = client.client_id
        self.company_gstin, self.company_state = client.primary_gstin, client.state_code
        self.company_bank = f"502000{seed % 10**8:08d}"
        cal = config.audit.working_calendar
        self.holidays = load_holidays(
            cal.holiday_sets,
            range(start.year, end.year + 1),
            self.company_state if cal.state_holidays else None,
        )
        self.calendar = Calendar(start, end, self.holidays, {3: 1.6, 4: 0.8})
        self.factory = MasterFactory(self.rng, self.fake, self.company_state, self.client_id)
        self.masters = Masters()
        self.drafts: dict[str, Draft] = {}
        self.labels: list[Label] = []
        self.recurring: list[RecurringSeries] = []
        self.gstr2b_excluded: set[str] = set()
        self._vid = itertools.count(1)
        self._purchase_by_vendor: dict[str, list[str]] = defaultdict(list)
        self.vendor_by_party: dict[str, VendorProfile] = {}
        self.true_gstins: dict[str, str] = {}
        self.payment_for: dict[str, list[str]] = defaultdict(list)

    # ------------------------------------------------------------------ helpers

    def n(self, base: float) -> int:
        """Scale a count, keeping at least 1."""
        return max(1, round(base * self.scale))

    @property
    def years(self) -> float:
        """Length of the generated period in years."""
        return ((self.end - self.start).days + 1) / 365.0

    def new_id(self) -> str:
        """Next voucher id."""
        return f"SV{next(self._vid):07d}"

    def add(self, draft: Draft) -> Draft:
        """Register a draft."""
        self.drafts[draft.voucher_id] = draft
        return draft

    def label(
        self,
        kind: str,
        voucher_id: str | None,
        *,
        legit: bool = False,
        target: FlagTarget = FlagTarget.VOUCHER,
        target_id: str | None = None,
        related: tuple[str, ...] = (),
        note: str = "",
    ) -> None:
        """Record ground truth."""
        self.labels.append(
            Label(
                label=LabelKind.LEGIT_EDGE if legit else LabelKind.ANOMALY,
                kind=kind,
                target=target,
                target_id=target_id or voucher_id or "",
                voucher_id=voucher_id,
                related_ids=related,
                note=note,
            )
        )

    def business_time(self) -> time:
        """Posting time clustered in office hours."""
        minutes = int(min(max(self.rng.gauss(13.5 * 60, 150), 9 * 60 + 15), 19 * 60 + 45))
        return time(minutes // 60, minutes % 60, self.rng.randint(0, 59))

    def lognormal_paise(self, mu: float, sigma: float) -> int:
        """Log-normal amount in paise; most invoices have paise, some are whole rupees."""
        rupees = float(self.np.lognormal(mu, sigma))
        rupees = min(max(rupees, 150.0), 50_000_000.0)
        paise = round(rupees * 100)
        return paise if self.rng.random() < 0.6 else (paise // 100) * 100

    def maker(self) -> str:
        """Random data-entry user."""
        return self.rng.choice(self.masters.makers)

    def approver_for(self, amount_paise: int, exclude: str | None = None) -> str:
        """Approver of the right seniority for the amount, not the maker."""
        role = self.cfg.audit.required_role(Decimal(amount_paise) / 100)
        pool = [e for e in self.masters.approvers[role] if e != exclude]
        return self.rng.choice(pool)

    def amount(self, draft: Draft) -> int:
        """Current amount of a draft in paise."""
        return draft_amount(draft, self.company_state)

    def sync_payments(self, invoice: Draft) -> None:
        """After an invoice amount changes, make a single linked payment match it."""
        ids = [p for p in self.payment_for.get(invoice.voucher_id, []) if p in self.drafts]
        if len(ids) == 1:
            self.drafts[ids[0]].amount_paise = self.amount(invoice)

    def purchases_of(self, party_id: str) -> list[Draft]:
        """Live purchase invoices of a vendor."""
        return [
            self.drafts[i] for i in self._purchase_by_vendor.get(party_id, []) if i in self.drafts
        ]

    def clamp(self, d: date) -> date:
        """Keep a date inside the generated period."""
        return min(max(d, self.start), self.end)

    # ------------------------------------------------------------------ masters

    def build_masters(self) -> None:
        """Employees, vendors and customers."""
        roles = [
            ("Accounts Executive", "Accounts", 6, None),
            ("Senior Accountant", "Accounts", 3, "EXECUTIVE"),
            ("Finance Manager", "Finance", 3, "MANAGER"),
            ("Director Finance", "Management", 2, "DIRECTOR"),
            ("Managing Director", "Management", 1, "BOARD"),
        ]
        others = ["Production", "Stores", "Sales", "HR", "Purchase", "Quality", "Maintenance"]
        limits = {x.role: x.max_inr for x in self.cfg.audit.approval_limits}
        approvers: dict[str, list[str]] = defaultdict(list)
        seq = itertools.count(1)
        for title, dept, count, approver_role in roles:
            for _ in range(count):
                emp = self._employee(
                    f"E{next(seq):04d}", title, dept, limits.get(approver_role or "")
                )
                self.masters.employees.append(emp)
                if approver_role:
                    approvers[approver_role].append(emp.employee_id)
                else:
                    self.masters.makers.append(emp.employee_id)
        for _ in range(30):
            dept = self.rng.choice(others)
            self.masters.employees.append(self._employee(f"E{next(seq):04d}", "Staff", dept, None))
        # A senior role may always approve less; pools include everyone more senior.
        ordered = [x.role for x in self.cfg.audit.approval_limits]
        self.masters.approvers = {
            role: [e for r in ordered[i:] for e in approvers[r]] for i, role in enumerate(ordered)
        }

        items = list(_PURCHASE_WEIGHTS)
        weights = list(_PURCHASE_WEIGHTS.values())
        by_code = {i.code: i for i in PURCHASE_ITEMS}
        for _ in range(self.n(500)):
            item = by_code[self.rng.choices(items, weights)[0]]
            self.add_vendor(item)

        s_items = {i.code: i for i in SALES_ITEMS}
        for _ in range(self.n(740)):
            item = s_items[self.rng.choices(list(_SALES_WEIGHTS), list(_SALES_WEIGHTS.values()))[0]]
            roll = self.rng.random()
            if roll < 0.03:
                party = self.factory.party(
                    PartyKind.CUSTOMER,
                    registered=False,
                    state=FOREIGN_POS,
                    name=self.fake.company(),
                )
                profile = CustomerProfile(party, item, item.mu + 0.8, item.yearly_per_party, True)
            elif roll < 0.05:
                party = self.factory.party(PartyKind.CUSTOMER, registered=True)
                profile = CustomerProfile(
                    party, item, item.mu + 0.5, item.yearly_per_party, is_sez=True
                )
            elif roll < 0.60:
                party = self.factory.party(PartyKind.CUSTOMER, registered=True)
                profile = CustomerProfile(party, item, item.mu, item.yearly_per_party)
            else:
                party = self.factory.party(
                    PartyKind.CUSTOMER,
                    registered=False,
                    name=self.fake.name(),
                    pan_type="P",
                    state=self.factory.state(0.7),
                )
                # Mostly small retail buyers, with a tail of large inter-state ones (B2CL).
                profile = CustomerProfile(party, item, item.mu - 1.3, item.yearly_per_party * 0.5)
            profile.yearly *= float(self.np.lognormal(0, 0.5))
            self.masters.customers.append(profile)

    def _employee(self, emp_id: str, role: str, dept: str, limit: Decimal | None) -> Employee:
        name = self.fake.name()
        return Employee(
            client_id=self.client_id,
            employee_id=emp_id,
            name=name,
            department=dept,
            role=role,
            pan=self.factory.pan("P", name.split()[-1]),
            bank_account=self.factory.bank_account(),
            phone=self.factory.phone(),
            address=self.fake.address().replace("\n", ", "),
            approval_limit=limit,
        )

    def add_vendor(
        self, item: Item, *, registered: bool | None = None, party: Party | None = None
    ) -> VendorProfile:
        """Create and register a vendor for ``item``."""
        if party is None:
            if registered is None:
                registered = self.rng.random() < item.vendor_registered_share
            party = self.factory.party(PartyKind.VENDOR, registered=registered)
        prefix = "".join(c for c in party.name.upper() if c.isalpha())[:3] or "INV"
        profile = VendorProfile(
            party=party,
            item=item,
            mu=item.mu + float(self.np.normal(0, 0.5)),
            yearly=item.yearly_per_party * float(self.np.lognormal(0, 0.5)),
            invoice_style=self.rng.randint(0, 3),
            invoice_prefix=prefix,
            next_invoice=self.rng.randint(1, 900),
        )
        self.masters.vendors.append(profile)
        self.vendor_by_party[party.party_id] = profile
        return profile

    def vendor_invoice_no(self, vendor: VendorProfile, d: date) -> str:
        """Vendor's own invoice number, in one of several real-world styles."""
        n = vendor.next_invoice
        vendor.next_invoice += self.rng.randint(1, 4)  # vendors bill other customers too
        style = vendor.invoice_style
        if style == 0:
            return f"{vendor.invoice_prefix}-{n}"
        if style == 1:
            return f"{vendor.invoice_prefix}/{fy_short(d)}/{n:04d}"
        if style == 2:
            return str(n)
        return f"INV{n:05d}"

    # ------------------------------------------------------------------ activity

    def line_specs(
        self, item: Item, d: date, taxable_paise: int, *, n_lines: int = 1
    ) -> list[LineSpec]:
        """Split a taxable value over ``n_lines`` lines of the same item."""
        if n_lines == 1:
            parts = [taxable_paise]
        else:
            cuts = sorted(self.rng.sample(range(1, 100), n_lines - 1))
            shares = [b - a for a, b in zip([0, *cuts], [*cuts, 100], strict=True)]
            parts = [taxable_paise * s // 100 for s in shares]
            parts[-1] += taxable_paise - sum(parts)
        return [
            LineSpec(
                gl_account=item.gl_account,
                hsn_sac=item.hsn_sac,
                description=item.description,
                supply_type=item.supply_type,
                itc_category=item.itc,
                taxable_paise=p,
                rate=item.rate_on(d),
            )
            for p in parts
        ]

    def purchase_invoice(
        self,
        vendor: VendorProfile,
        invoice_date: date,
        taxable_paise: int,
        *,
        posting_date: date | None = None,
        n_lines: int = 1,
        item: Item | None = None,
    ) -> Draft:
        """Create a purchase invoice draft (approver assigned at finalisation)."""
        item = item or vendor.item
        party = vendor.party
        posting = posting_date or self.clamp(
            self.calendar.next_working(invoice_date + timedelta(self.rng.randint(0, 7)))
        )
        draft = Draft(
            voucher_id=self.new_id(),
            voucher_type=VoucherType.PURCHASE_INVOICE,
            direction=Direction.INWARD,
            series=SERIES[VoucherType.PURCHASE_INVOICE],
            posting_date=posting,
            posting_time=self.business_time(),
            party_id=party.party_id,
            party_name=party.name,
            party_gstin=party.gstin,
            party_state=party.state_code,
            place_of_supply=self.company_state,
            invoice_no=self.vendor_invoice_no(vendor, invoice_date),
            invoice_date=invoice_date,
            is_rcm=item.rcm_code is not None,
            lines=self.line_specs(item, invoice_date, taxable_paise, n_lines=n_lines),
            created_by=self.maker(),
            narration=f"Being {item.description.lower()} purchased from {party.name}",
        )
        self._purchase_by_vendor[party.party_id].append(draft.voucher_id)
        return self.add(draft)

    def payment(
        self,
        invoice: Draft,
        pay_date: date,
        amount_paise: int | None = None,
        *,
        voucher_type: VoucherType = VoucherType.PAYMENT,
        bank_account: str | None = None,
    ) -> Draft:
        """Payment (or advance) to the vendor of ``invoice``."""
        vendor = self.vendor_by_party.get(invoice.party_id or "")
        vendor_bank = vendor.party.bank_account if vendor else None
        draft = Draft(
            voucher_id=self.new_id(),
            voucher_type=voucher_type,
            direction=Direction.NONE,
            series=SERIES[voucher_type],
            posting_date=self.clamp(self.calendar.next_working(pay_date)),
            posting_time=self.business_time(),
            party_id=invoice.party_id,
            party_name=invoice.party_name,
            party_gstin=invoice.party_gstin,
            party_state=invoice.party_state,
            invoice_no=invoice.invoice_no,
            invoice_date=invoice.invoice_date,
            amount_paise=amount_paise if amount_paise is not None else self.amount(invoice),
            bank_account=bank_account or vendor_bank,
            created_by=self.maker(),
            narration=f"Being payment against bill {invoice.invoice_no}",
            link_id=invoice.voucher_id,
        )
        self.payment_for[invoice.voucher_id].append(draft.voucher_id)
        return self.add(draft)

    def gen_purchases(self) -> None:
        """Normal purchase invoices and their payments."""
        for vendor in list(self.masters.vendors):
            count = int(self.np.poisson(vendor.yearly * self.years))
            for _ in range(count):
                inv_date = self.calendar.sample(self.rng)
                n_lines = 1 if self.rng.random() < 0.75 else self.rng.randint(2, 3)
                inv = self.purchase_invoice(
                    vendor,
                    inv_date,
                    self.lognormal_paise(vendor.mu, vendor.item.sigma),
                    n_lines=n_lines,
                )
                self._settle(inv)

    def _settle(self, inv: Draft) -> None:
        if compliance.is_msme(self, inv.party_id):
            msme_days = self.cfg.audit.compliance.msme.payment_days
            pay_date = inv.doc_date + timedelta(self.rng.randint(7, msme_days - 6))
            if pay_date <= self.end - timedelta(5):
                self.payment(inv, pay_date)
            return  # an unpaid MSME bill near close is still within terms
        pay_date = inv.posting_date + timedelta(self.rng.randint(10, 75))
        recent = (self.end - inv.posting_date).days < 150
        if pay_date <= self.end and not (recent and self.rng.random() < 0.3):
            self.payment(inv, pay_date)

    def gen_recurring(self) -> None:
        """Recurring expense series (rent, security, internet, AMC, retainer)."""
        counts = {
            "RENT_OFFICE": 2,
            "RENT_WAREHOUSE": 1,
            "SECURITY": 2,
            "INTERNET": 3,
            "AMC": 2,
            "LEGAL_RETAINER": 1,
        }
        for template in RECURRING_TEMPLATES:
            for _ in range(counts.get(template.code, 1)):
                registered = template.item.vendor_registered_share > 0
                vendor = self.add_vendor(template.item, registered=registered)
                vendor.yearly = 0  # only billed through the series
                lo, hi = template.amount_range
                base = self.rng.randrange(lo, hi, 500) * 100
                series = RecurringSeries(template, vendor, base_taxable_paise=base)
                self.recurring.append(series)
                self._run_series(series)

    def _run_series(self, series: RecurringSeries) -> None:
        tpl = series.template
        step = 3 if tpl.period_days > 60 else 1
        first_month = self.rng.randint(0, 2)
        year, month = self.start.year, self.start.month + first_month
        amount = series.base_taxable_paise
        escalated_years: set[int] = set()
        while True:
            year += (month - 1) // 12
            month = (month - 1) % 12 + 1
            day = self.rng.randint(*tpl.window)
            d = date(year, month, day)
            if d > self.end:
                break
            if (
                tpl.april_escalation_pct
                and month == 4
                and d > self.start + timedelta(300)
                and year not in escalated_years
            ):
                escalated_years.add(year)
                amount = round(amount * (1 + tpl.april_escalation_pct / 100) / 100) * 100
                escalate = True
            else:
                escalate = False
            posting = d if d.weekday() != 6 else d + timedelta(1)
            inv = self.purchase_invoice(series.vendor, d, amount, posting_date=self.clamp(posting))
            inv.posting_time = self.business_time()
            series.invoice_ids.append(inv.voucher_id)
            if escalate:
                self.label(
                    "RENT_ESCALATION",
                    inv.voucher_id,
                    legit=True,
                    note=f"Contractual {tpl.april_escalation_pct}% April escalation",
                )
            self.payment(inv, posting + timedelta(self.rng.randint(0, 3)))
            month += step

    def gen_sales(self) -> None:
        """Sales invoices, receipts and some sales returns."""
        for cust in self.masters.customers:
            count = int(self.np.poisson(cust.yearly * self.years))
            party = cust.party
            for _ in range(count):
                d = self.calendar.sample(self.rng)
                taxable = self.lognormal_paise(cust.mu, cust.item.sigma)
                specs = self.line_specs(
                    cust.item, d, taxable, n_lines=1 if self.rng.random() < 0.8 else 2
                )
                pos = FOREIGN_POS if cust.is_export else party.state_code
                if cust.is_export or cust.is_sez:
                    supply = (
                        SupplyType.EXPORT_WITHOUT_PAYMENT
                        if cust.is_export
                        else SupplyType.SEZ_WITHOUT_PAYMENT
                    )
                    for s in specs:
                        if s.supply_type is SupplyType.TAXABLE:
                            s.supply_type = supply
                inv = self.add(
                    Draft(
                        voucher_id=self.new_id(),
                        voucher_type=VoucherType.SALES_INVOICE,
                        direction=Direction.OUTWARD,
                        series=SERIES[VoucherType.SALES_INVOICE],
                        posting_date=d,
                        posting_time=self.business_time(),
                        party_id=party.party_id,
                        party_name=party.name,
                        party_gstin=party.gstin,
                        party_state=party.state_code,
                        place_of_supply=pos,
                        invoice_date=d,
                        lines=specs,
                        created_by=self.maker(),
                        narration=f"Sale of {cust.item.description.lower()}",
                    )
                )
                rec_date = d + timedelta(self.rng.randint(15, 90))
                if rec_date <= self.end and self.rng.random() < 0.9:
                    self.add(
                        Draft(
                            voucher_id=self.new_id(),
                            voucher_type=VoucherType.RECEIPT,
                            direction=Direction.NONE,
                            series=SERIES[VoucherType.RECEIPT],
                            posting_date=self.calendar.next_working(rec_date),
                            posting_time=self.business_time(),
                            party_id=party.party_id,
                            party_name=party.name,
                            party_gstin=party.gstin,
                            party_state=party.state_code,
                            amount_paise=self.amount(inv),
                            bank_account=self.company_bank,
                            created_by=self.maker(),
                            narration="Being amount received",
                            link_id=inv.voucher_id,
                        )
                    )
                if self.rng.random() < 0.02:
                    self._credit_note(inv)

    def _credit_note(self, inv: Draft) -> None:
        d = inv.posting_date + timedelta(self.rng.randint(5, 40))
        if d > self.end:
            return
        first = inv.lines[0]
        share = self.rng.uniform(0.1, 0.6)
        spec = LineSpec(**{**first.__dict__, "taxable_paise": int(first.taxable_paise * share)})
        spec.gl_account = "Sales Returns"
        note = self.add(
            Draft(
                voucher_id=self.new_id(),
                voucher_type=VoucherType.CREDIT_NOTE,
                direction=Direction.OUTWARD,
                series=SERIES[VoucherType.CREDIT_NOTE],
                posting_date=self.calendar.next_working(d),
                posting_time=self.business_time(),
                party_id=inv.party_id,
                party_name=inv.party_name,
                party_gstin=inv.party_gstin,
                party_state=inv.party_state,
                place_of_supply=inv.place_of_supply,
                lines=[spec],
                created_by=self.maker(),
                narration="Goods returned by customer",
                link_id=inv.voucher_id,
            )
        )
        self.label("LEGIT_CREDIT_NOTE", note.voucher_id, legit=True, related=(inv.voucher_id,))

    # ------------------------------------------------------------------ legit edge cases

    def gen_legit_edges(self) -> None:
        """Legitimate entries that look suspicious, so benchmarks reflect real difficulty."""
        rng = self.rng
        purchases = [
            d for d in self.drafts.values() if d.voucher_type is VoucherType.PURCHASE_INVOICE
        ]

        # Advance plus balance instead of a single payment.
        big = [
            p
            for p in purchases
            if self.amount(p) > 200_000_00
            and self.payment_for.get(p.voucher_id)
            and not compliance.is_msme(self, p.party_id)
        ]
        for inv in rng.sample(big, min(len(big), self.n(120))):
            for pid in self.payment_for.pop(inv.voucher_id):
                self.drafts.pop(pid, None)
            total = self.amount(inv)
            adv = round(total * rng.uniform(0.3, 0.5) / 100) * 100
            a = self.payment(
                inv,
                self.clamp(inv.doc_date - timedelta(rng.randint(5, 30))),
                adv,
                voucher_type=VoucherType.ADVANCE_PAID,
            )
            a.narration = f"Advance against PO for {inv.party_name}"
            b = self.payment(inv, inv.posting_date + timedelta(rng.randint(10, 45)), total - adv)
            for v in (a, b):
                self.label(
                    "ADVANCE_PLUS_BALANCE", v.voucher_id, legit=True, related=(inv.voucher_id,)
                )

        # Purchase returns (debit notes).
        for inv in rng.sample(purchases, min(len(purchases), self.n(80))):
            d = inv.posting_date + timedelta(rng.randint(3, 30))
            if d > self.end or inv.is_rcm:
                continue
            first = inv.lines[0]
            spec = LineSpec(
                **{
                    **first.__dict__,
                    "taxable_paise": int(first.taxable_paise * rng.uniform(0.05, 0.3)),
                }
            )
            spec.gl_account = "Purchase Returns"
            note = self.add(
                Draft(
                    voucher_id=self.new_id(),
                    voucher_type=VoucherType.DEBIT_NOTE,
                    direction=Direction.INWARD,
                    series=SERIES[VoucherType.DEBIT_NOTE],
                    posting_date=self.calendar.next_working(d),
                    posting_time=self.business_time(),
                    party_id=inv.party_id,
                    party_name=inv.party_name,
                    party_gstin=inv.party_gstin,
                    party_state=inv.party_state,
                    place_of_supply=inv.place_of_supply,
                    original_invoice_no=inv.invoice_no,
                    original_invoice_date=inv.invoice_date,
                    lines=[spec],
                    created_by=self.maker(),
                    narration="Defective material returned",
                    link_id=inv.voucher_id,
                )
            )
            self.label("LEGIT_DEBIT_NOTE", note.voucher_id, legit=True, related=(inv.voucher_id,))

        # Provision and reversal journal pairs (+X then -X).
        for _ in range(self.n(90)):
            d = self.calendar.sample(rng)
            amt = self.lognormal_paise(11.0, 1.0)
            gl = rng.choice(["Provision for Expenses", "Outstanding Expenses", "Prepaid Expenses"])

            def legs(sign: int, gl: str = gl, amt: int = amt) -> list[LineSpec]:
                """Signed journal legs: the expense GL and its balancing payable."""
                return [
                    LineSpec(
                        gl,
                        None,
                        None,
                        SupplyType.NON_GST,
                        ItcCategory.NOT_APPLICABLE,
                        sign * amt,
                        Decimal(0),
                    ),
                    LineSpec(
                        "Expenses Payable",
                        None,
                        None,
                        SupplyType.NON_GST,
                        ItcCategory.NOT_APPLICABLE,
                        -sign * amt,
                        Decimal(0),
                    ),
                ]

            opening = self.add(
                Draft(
                    voucher_id=self.new_id(),
                    voucher_type=VoucherType.JOURNAL,
                    direction=Direction.NONE,
                    series=SERIES[VoucherType.JOURNAL],
                    posting_date=d,
                    posting_time=self.business_time(),
                    lines=legs(1),
                    amount_paise=amt,
                    created_by=self.maker(),
                    narration=f"Being {gl.lower()} booked",
                )
            )
            rd = self.calendar.next_working(
                self.clamp(d + timedelta(rng.choice([0, 1, 1, 2, 15, 30])))
            )
            closing = self.add(
                Draft(
                    voucher_id=self.new_id(),
                    voucher_type=VoucherType.JOURNAL,
                    direction=Direction.NONE,
                    series=SERIES[VoucherType.JOURNAL],
                    posting_date=rd,
                    posting_time=self.business_time(),
                    lines=legs(-1),
                    amount_paise=-amt,
                    is_reversal=True,
                    created_by=self.maker(),
                    narration=f"Reversal of {gl.lower()} entry",
                    link_id=opening.voucher_id,
                )
            )
            for v in (opening, closing):
                self.label(
                    "LEGIT_REVERSAL",
                    v.voucher_id,
                    legit=True,
                    related=(closing.voucher_id if v is opening else opening.voucher_id,),
                )

        # Bank-to-cash contra entries: legitimately round amounts.
        for _ in range(self.n(300)):
            amt = rng.randrange(10_000, 100_001, 5_000) * 100
            spec = LineSpec(
                "Cash in Hand",
                None,
                None,
                SupplyType.NON_GST,
                ItcCategory.NOT_APPLICABLE,
                amt,
                Decimal(0),
            )
            v = self.add(
                Draft(
                    voucher_id=self.new_id(),
                    voucher_type=VoucherType.CONTRA,
                    direction=Direction.NONE,
                    series=SERIES[VoucherType.CONTRA],
                    posting_date=self.calendar.sample(rng),
                    posting_time=self.business_time(),
                    lines=[spec],
                    amount_paise=amt,
                    bank_account=self.company_bank,
                    created_by=self.maker(),
                    narration="Cash withdrawn for petty expenses",
                )
            )
            self.label("LEGIT_CONTRA", v.voucher_id, legit=True)

        # Fixed-price suppliers: same amount, different invoice numbers, all genuine.
        candidates = [
            v
            for v in self.masters.vendors
            if v.item.code in {"PACKING", "CONSUMABLES"}
            and len(self._purchase_by_vendor[v.party.party_id]) >= 6
        ]
        for vendor in rng.sample(candidates, min(len(candidates), self.n(12))):
            ids = self._purchase_by_vendor[vendor.party.party_id]
            fixed = self.amount(self.drafts[ids[0]])
            taxable = round(fixed / (1 + float(vendor.item.rate_v1) / 100))
            for vid in ids:
                draft = self.drafts[vid]
                draft.lines = self.line_specs(vendor.item, draft.doc_date, taxable)
                for pid in self.payment_for.get(vid, []):
                    self.drafts[pid].amount_paise = self.amount(draft)
            self.label(
                "FIXED_PRICE_REPEAT",
                None,
                legit=True,
                target=FlagTarget.PARTY,
                target_id=vendor.party.party_id,
                note="Rate-contract supplier",
            )

        # Year-end bulk buying, some posted on the closing weekend.
        fy_ends = [date(y, 3, 31) for y in range(self.start.year + 1, self.end.year + 1)]
        material = [
            v for v in self.masters.vendors if v.item.code in {"RAW_STEEL", "CEMENT", "PACKING"}
        ]
        for _ in range(self.n(40)):
            fy_end = rng.choice(fy_ends)
            vendor = rng.choice(material)
            inv_date = fy_end - timedelta(rng.randint(0, 7))
            posting = fy_end - timedelta(rng.randint(0, 2))
            inv = self.purchase_invoice(
                vendor, inv_date, self.lognormal_paise(vendor.mu + 1.2, 0.5), posting_date=posting
            )
            self._settle(inv)
            self.label("YEAR_END_BULK", inv.voucher_id, legit=True)
            if not self.calendar.is_working(posting):
                self.label("LEGIT_WEEKEND", inv.voucher_id, legit=True, note="Year-end closing")

        # Occasional genuine Sunday postings during busy periods.
        pool = [
            d
            for d in self.drafts.values()
            if d.voucher_type in {VoucherType.SALES_INVOICE, VoucherType.PURCHASE_INVOICE}
        ]
        for draft in rng.sample(pool, min(len(pool), self.n(120))):
            sunday = draft.posting_date + timedelta(6 - draft.posting_date.weekday())
            if sunday <= self.end and (draft.invoice_date is None or draft.invoice_date <= sunday):
                draft.posting_date = sunday
                if draft.voucher_type is VoucherType.SALES_INVOICE:
                    draft.invoice_date = sunday
                self.label("LEGIT_WEEKEND", draft.voucher_id, legit=True)

    # ------------------------------------------------------------------ finalisation

    def assign_approvers(self) -> None:
        """Give every draft that needs one an approver of the right level."""
        for draft in self.drafts.values():
            if draft.voucher_type in _NEEDS_APPROVAL and draft.approved_by is None:
                draft.approved_by = self.approver_for(abs(self.amount(draft)), draft.created_by)

    def number_vouchers(self) -> None:
        """Assign voucher numbers per series per FY, in posting order."""
        live = [d for d in self.drafts.values() if not d.deleted]
        live.sort(key=lambda d: (d.posting_date, d.posting_time or time(0), d.voucher_id))
        counters: dict[tuple[str, str], int] = defaultdict(int)
        for draft in live:
            fy = fy_short(
                draft.doc_date
                if draft.voucher_type is VoucherType.SALES_INVOICE
                else draft.posting_date
            )
            counters[(draft.series, fy)] += 1
            draft.voucher_no = f"{draft.series}/{fy}/{counters[(draft.series, fy)]:05d}"
            if draft.voucher_type is VoucherType.SALES_INVOICE:
                draft.invoice_no = draft.voucher_no
        for draft in live:
            if draft.voucher_type is VoucherType.CREDIT_NOTE and draft.link_id:
                original = self.drafts[draft.link_id]
                draft.original_invoice_no = original.invoice_no
                draft.original_invoice_date = original.invoice_date
                draft.invoice_no = draft.voucher_no
                draft.invoice_date = draft.posting_date
            if draft.voucher_type is VoucherType.RECEIPT and draft.link_id:
                draft.invoice_no = self.drafts[draft.link_id].invoice_no
                draft.invoice_date = self.drafts[draft.link_id].invoice_date

    def finalise(self) -> SyntheticLedger:
        """Freeze drafts into validated vouchers."""
        live = sorted(
            (d for d in self.drafts.values() if not d.deleted),
            key=lambda d: (d.posting_date, d.posting_time or time(0), d.voucher_id),
        )
        vouchers = [
            to_voucher(d, self.client_id, self.company_gstin, self.company_state) for d in live
        ]
        live_ids = {v.voucher_id for v in vouchers}
        labels = [x for x in self.labels if x.voucher_id is None or x.voucher_id in live_ids]
        parties = {p.party_id: p for p in self.masters.parties()}
        for vendor in self.masters.vendors:  # injected changes (e.g. corrupted GSTIN) win
            parties[vendor.party.party_id] = vendor.party
        manifest = {
            "generator": "audit_engine.synthetic",
            "seed": self.seed,
            "scale": self.scale,
            "period": [self.start.isoformat(), self.end.isoformat()],
            "client_id": self.client_id,
            "client_name": self.client.name,
            "company_gstin": self.company_gstin,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "vouchers": len(vouchers),
            "lines": sum(len(v.lines) for v in vouchers),
            "parties": len(parties),
            "employees": len(self.masters.employees),
            "anomaly_vouchers": len(
                {x.voucher_id for x in labels if x.label is LabelKind.ANOMALY and x.voucher_id}
            ),
            "legit_edge_vouchers": len(
                {x.voucher_id for x in labels if x.label is LabelKind.LEGIT_EDGE and x.voucher_id}
            ),
        }
        return SyntheticLedger(
            client=self.client,
            company_gstin=self.company_gstin,
            company_state=self.company_state,
            vouchers=vouchers,
            parties=list(parties.values()),
            employees=list(self.masters.employees),
            labels=labels,
            gstr2b_excluded=frozenset(self.gstr2b_excluded & live_ids),
            true_gstins=dict(self.true_gstins),
            manifest=manifest,
        )

    def run(self) -> SyntheticLedger:
        """Full pipeline: masters, activity, edge cases, anomalies, numbering."""
        self.build_masters()
        compliance.mark_msme_vendors(self)
        self.gen_purchases()
        self.gen_recurring()
        self.gen_sales()
        self.gen_legit_edges()
        anomalies.inject_before_numbering(self)
        compliance.apply_tds(self)
        compliance.set_payment_modes(self)
        ctx = self._anomaly_ctx  # type: ignore[attr-defined]
        compliance.inject_tds(ctx)
        compliance.inject_cash(ctx)
        compliance.inject_msme_late(ctx)
        self.assign_approvers()
        anomalies.inject_after_approvals(self)
        self.number_vouchers()
        anomalies.inject_after_numbering(self)
        compliance.assign_irns(self)
        compliance.inject_missing_irn(ctx)
        compliance.set_altered_at(self)
        compliance.inject_backdated_alterations(ctx)
        return self.finalise()


def generate_ledger(
    config: AppConfig,
    client: Client | None = None,
    *,
    seed: int = 42,
    scale: float = 1.0,
    **kwargs: Any,
) -> SyntheticLedger:
    """Generate a synthetic ledger for one client. ``scale=1.0`` gives about 50,000 vouchers."""
    from audit_engine.synthetic.portfolio import DEMO_CLIENTS  # noqa: PLC0415

    return LedgerGenerator(
        config, client or DEMO_CLIENTS[0], seed=seed, scale=scale, **kwargs
    ).run()
