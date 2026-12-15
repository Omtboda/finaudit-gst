"""Labelled anomaly injectors, one per detector the engine will have.

Each injector picks vouchers no other injector or legitimate edge case has touched,
so every label has a single clear cause. Counts are shares of an overall budget of
``anomaly_rate × vouchers``.
"""

from __future__ import annotations

import copy
from collections import defaultdict
from collections.abc import Callable
from datetime import date, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from audit_engine.domain.enums import FlagTarget, ItcCategory, PartyKind, SupplyType, VoucherType
from audit_engine.domain.gstin import build_gstin
from audit_engine.synthetic.catalog import PURCHASE_ITEMS
from audit_engine.synthetic.drafts import Draft, LabelKind

if TYPE_CHECKING:
    from audit_engine.synthetic.generator import LedgerGenerator

#: Share of the anomaly budget given to each type (voucher counts are approximate for
#: party-level types, which affect all of a vendor's vouchers).
SHARES: dict[str, float] = {
    "EXACT_DUPLICATE": 0.10,
    "FUZZY_DUPLICATE": 0.08,
    "SHARED_BANK_VENDOR": 0.04,
    "THRESHOLD_SPLIT": 0.06,
    "ROUND_NUMBER_VENDOR": 0.05,
    "GHOST_VENDOR": 0.05,
    "RSF_OUTLIER": 0.015,
    "FABRICATED_AMOUNTS": 0.04,
    "GST_SPLIT_ERROR": 0.05,
    "GST_RATE_ERROR": 0.04,
    "GST_AMOUNT_ERROR": 0.05,
    "INVALID_GSTIN": 0.03,
    "REC_AMOUNT_CREEP": 0.015,
    "REC_DATE_DRIFT": 0.01,
    "REC_DOUBLE_BILLING": 0.01,
    "MISSING_IN_2B": 0.06,
    "ITC_180_UNPAID": 0.02,
    "OFF_HOURS_POSTING": 0.05,
    "SOD_VIOLATION": 0.08,
    "APPROVAL_LIMIT_BREACH": 0.04,
    "APPROVAL_COLLUSION": 0.04,
    "BACKDATED_SEQUENCE": 0.03,
    "VOUCHER_GAP": 0.02,
    "TDS_NOT_DEDUCTED": 0.03,
    "TDS_SHORT_DEDUCTED": 0.02,
    "CASH_PAYMENT_OVER_LIMIT": 0.03,
    "CASH_RECEIPT_OVER_LIMIT": 0.015,
    "MSME_LATE_PAYMENT": 0.025,
    "EINVOICE_MISSING_IRN": 0.025,
    "BACKDATED_ALTERATION": 0.03,
}


class _Ctx:
    """Bookkeeping shared by injectors: budget and which vouchers are already used."""

    def __init__(self, g: LedgerGenerator) -> None:
        self.g = g
        self.budget = g.anomaly_rate * len(g.drafts)
        self.touched: set[str] = {x.voucher_id for x in g.labels if x.voucher_id}
        self.touched_parties: set[str] = {
            x.target_id for x in g.labels if x.target is FlagTarget.PARTY
        }
        self.recurring_ids = {i for s in g.recurring for i in s.invoice_ids}
        self.recurring_parties = {s.vendor.party.party_id for s in g.recurring}

    def count(self, kind: str, per_item: float = 1.0) -> int:
        """Number of injections for ``kind``; ``per_item`` is vouchers per injection."""
        return max(1, round(self.budget * SHARES[kind] / per_item))

    def free_purchases(
        self,
        *,
        registered: bool | None = None,
        rcm: bool | None = False,
        taxable_only: bool = False,
        min_amount: int = 0,
    ) -> list[Draft]:
        """Untouched, non-recurring purchase invoices matching the filters."""
        out = []
        for d in self.g.drafts.values():
            if d.voucher_type is not VoucherType.PURCHASE_INVOICE or d.voucher_id in self.touched:
                continue
            if d.voucher_id in self.recurring_ids or d.party_id in self.touched_parties:
                continue
            if registered is not None and bool(d.party_gstin) != registered:
                continue
            if rcm is not None and d.is_rcm != rcm:
                continue
            if taxable_only and any(x.supply_type is not SupplyType.TAXABLE for x in d.lines):
                continue
            if min_amount and self.g.amount(d) < min_amount:
                continue
            out.append(d)
        return out

    def free_vendors(
        self,
        min_invoices: int,
        predicate: Callable[[Draft], bool] | None = None,
        max_invoices: int | None = None,
    ) -> list[str]:
        """Vendors with ``min..max`` untouched invoices and no party-level label yet."""
        cap = max_invoices or min_invoices * 2
        by_party: dict[str, list[Draft]] = defaultdict(list)
        for d in self.free_purchases(rcm=None):
            if d.party_id and (predicate is None or predicate(d)):
                by_party[d.party_id].append(d)
        return [
            p
            for p, ds in by_party.items()
            if min_invoices <= len(ds) <= cap
            and len(self.g.purchases_of(p)) == len(ds)
            and p not in self.recurring_parties
        ]

    def mark(self, *ids: str) -> None:
        """Reserve vouchers so no other injector reuses them."""
        self.touched.update(ids)


def _clone(g: LedgerGenerator, src: Draft) -> Draft:
    new = copy.deepcopy(src)
    new.voucher_id = g.new_id()
    new.approved_by = None
    new.created_by = g.maker()
    new.posting_time = g.business_time()
    new.link_id = None
    return g.add(new)


def _clone_payment(g: LedgerGenerator, original: Draft, clone: Draft, days: int) -> Draft | None:
    pay_date = clone.posting_date + timedelta(days)
    if pay_date > g.end:
        return None
    return g.payment(clone, pay_date)


# ---------------------------------------------------------------------- duplicates


def exact_duplicates(c: _Ctx) -> None:
    """Same vendor, invoice number, date and amount booked twice."""
    g = c.g
    pool = c.free_purchases(rcm=None)
    for inv in g.rng.sample(pool, min(len(pool), c.count("EXACT_DUPLICATE", 1.4))):
        dup = _clone(g, inv)
        dup.posting_date = g.clamp(
            g.calendar.next_working(inv.posting_date + timedelta(g.rng.randint(1, 20)))
        )
        g._purchase_by_vendor[inv.party_id or ""].append(dup.voucher_id)
        c.mark(inv.voucher_id, dup.voucher_id)
        g.label(
            "EXACT_DUPLICATE",
            dup.voucher_id,
            related=(inv.voucher_id,),
            note="Same vendor, invoice no, date and amount",
        )
        if g.rng.random() < 0.4 and (pay := _clone_payment(g, inv, dup, g.rng.randint(5, 30))):
            originals = tuple(g.payment_for.get(inv.voucher_id, []))
            c.mark(pay.voucher_id, *originals)
            g.label(
                "EXACT_DUPLICATE_PAYMENT",
                pay.voucher_id,
                related=originals,
                note="Second payment for the same bill",
            )


def _alter_invoice_no(g: LedgerGenerator, inv_no: str) -> str:
    options = [
        lambda s: s + "A",
        lambda s: s + "-1",
        lambda s: s.replace("-", "/") if "-" in s else s + "/R",
        lambda s: s + " R",
        lambda s: "0" + s,
    ]
    altered = g.rng.choice(options)(inv_no)
    return altered if altered != inv_no else inv_no + "B"


def fuzzy_duplicates(c: _Ctx) -> None:
    """Same vendor and amount within days, invoice number slightly altered."""
    g = c.g
    pool = c.free_purchases(rcm=None)
    for inv in g.rng.sample(pool, min(len(pool), c.count("FUZZY_DUPLICATE", 1.5))):
        dup = _clone(g, inv)
        dup.invoice_no = _alter_invoice_no(g, inv.invoice_no or "INV1")
        shift = timedelta(g.rng.randint(0, 6))
        dup.invoice_date = g.clamp(inv.doc_date + shift)
        dup.posting_date = g.clamp(
            g.calendar.next_working(inv.posting_date + shift + timedelta(g.rng.randint(0, 2)))
        )
        g._purchase_by_vendor[inv.party_id or ""].append(dup.voucher_id)
        c.mark(inv.voucher_id, dup.voucher_id)
        g.label(
            "FUZZY_DUPLICATE",
            dup.voucher_id,
            related=(inv.voucher_id,),
            note=f"{inv.invoice_no!r} vs {dup.invoice_no!r}",
        )
        if g.rng.random() < 0.5 and (pay := _clone_payment(g, inv, dup, g.rng.randint(5, 30))):
            c.mark(pay.voucher_id)
            g.label(
                "FUZZY_DUPLICATE",
                pay.voucher_id,
                related=(inv.voucher_id,),
                note="Payment of the altered duplicate bill",
            )


def shared_bank_vendors(c: _Ctx) -> None:
    """A second vendor master that uses an existing vendor's bank account."""
    g = c.g
    vendors = c.free_vendors(4, max_invoices=60)
    n = c.count("SHARED_BANK_VENDOR", 8)
    for party_id in g.rng.sample(vendors, min(len(vendors), n)):
        original = g.vendor_by_party[party_id]
        shadow_party = g.factory.party(PartyKind.VENDOR, registered=g.rng.random() < 0.6)
        shadow_party = shadow_party.model_copy(
            update={"bank_account": original.party.bank_account, "ifsc": original.party.ifsc}
        )
        shadow = g.add_vendor(original.item, party=shadow_party)
        shadow.yearly = 0
        c.touched_parties.update({party_id, shadow_party.party_id})
        g.label(
            "SHARED_BANK_VENDOR",
            None,
            target=FlagTarget.PARTY,
            target_id=shadow_party.party_id,
            related=(party_id,),
            note="Different vendor, same bank account",
        )
        for inv in g.rng.sample(g.purchases_of(party_id), g.rng.randint(3, 4)):
            d = g.clamp(inv.doc_date + timedelta(g.rng.randint(-10, 10)))
            copy_inv = g.purchase_invoice(
                shadow, d, sum(x.taxable_paise for x in inv.lines), item=original.item
            )
            copy_inv.lines = copy.deepcopy(inv.lines)
            for spec in copy_inv.lines:
                spec.rate = original.item.rate_on(d)
            c.mark(inv.voucher_id, copy_inv.voucher_id)
            g.label(
                "SHARED_BANK_VENDOR",
                copy_inv.voucher_id,
                related=(inv.voucher_id,),
                note="Same amount billed by a vendor sharing the bank account",
            )
            if pay := _clone_payment(g, inv, copy_inv, g.rng.randint(5, 30)):
                c.mark(pay.voucher_id)
                g.label("SHARED_BANK_VENDOR", pay.voucher_id, related=(inv.voucher_id,))


# ---------------------------------------------------------------------- policy


def threshold_splitting(c: _Ctx) -> None:
    """Several invoices just under an approval limit within a short window."""
    g = c.g
    cfg = g.cfg.audit.threshold_splitting
    limits = g.cfg.audit.limit_values
    vendors = [
        v
        for v in g.masters.vendors
        if v.party.gstin
        and v.item.rcm_code is None
        and v.item.supply_type is SupplyType.TAXABLE
        and v.party.party_id not in c.touched_parties
        and v.party.party_id not in c.recurring_parties
        and v.item.code not in {"MACHINERY", "MOTOR_CAR"}
    ]
    for _ in range(c.count("THRESHOLD_SPLIT", 4)):
        vendor = g.rng.choice(vendors)
        limit = int(limits[0] if g.rng.random() < 0.75 else limits[1]) * 100
        start = g.calendar.sample(g.rng)
        cluster: list[str] = []
        for _ in range(g.rng.randint(cfg.min_invoices, cfg.min_invoices + 2)):
            d = g.clamp(
                g.calendar.next_working(start + timedelta(g.rng.randint(0, cfg.window_days - 1)))
            )
            target = g.rng.uniform(limit * (1 - cfg.band_below_limit_pct / 100 * 0.8), limit - 100)
            rate = vendor.item.rate_on(d)
            taxable = int(target / (1 + float(rate) / 100))
            inv = g.purchase_invoice(vendor, d, taxable)
            while g.amount(inv) >= limit:
                inv.lines[0].taxable_paise -= 100
            cluster.append(inv.voucher_id)
            g._settle(inv)
        c.mark(*cluster)
        c.touched_parties.add(vendor.party.party_id)
        for vid in cluster:
            g.label(
                "THRESHOLD_SPLIT",
                vid,
                related=tuple(x for x in cluster if x != vid),
                note=f"Just below approval limit ₹{limit // 100:,}",
            )


def _set_taxable(g: LedgerGenerator, inv: Draft, taxable_paise: int) -> None:
    total = sum(x.taxable_paise for x in inv.lines) or 1
    for spec in inv.lines:
        spec.taxable_paise = taxable_paise * spec.taxable_paise // total
    inv.lines[-1].taxable_paise += taxable_paise - sum(x.taxable_paise for x in inv.lines)
    g.sync_payments(inv)


def round_number_vendors(c: _Ctx) -> None:
    """A vendor whose bills are almost all exact multiples of ₹10,000."""
    g = c.g
    vendors = c.free_vendors(10, max_invoices=40)
    for party_id in g.rng.sample(vendors, min(len(vendors), c.count("ROUND_NUMBER_VENDOR", 14))):
        invoices = g.purchases_of(party_id)
        for inv in invoices:
            taxable = sum(x.taxable_paise for x in inv.lines)
            _set_taxable(g, inv, max(1, round(taxable / 1_000_000)) * 1_000_000)
            c.mark(inv.voucher_id)
            g.label(
                "ROUND_NUMBER_VENDOR", inv.voucher_id, note="Taxable value is a multiple of ₹10,000"
            )
        c.touched_parties.add(party_id)
        g.label("ROUND_NUMBER_VENDOR", None, target=FlagTarget.PARTY, target_id=party_id)


def ghost_vendors(c: _Ctx) -> None:
    """A vendor that shares a bank account, PAN, phone or address with an employee."""
    g = c.g
    item = next(i for i in PURCHASE_ITEMS if i.code == "PROFESSIONAL")
    employees = [e for e in g.masters.employees if e.role in {"Staff", "Accounts Executive"}]
    for emp in g.rng.sample(employees, min(len(employees), c.count("GHOST_VENDOR", 18))):
        link = g.rng.choice(["bank_account", "pan", "phone", "address"])
        registered = link == "pan" or g.rng.random() < 0.3
        party = g.factory.party(PartyKind.VENDOR, registered=False)
        update: dict[str, str | None] = {link: getattr(emp, link)}
        if registered:
            pan = emp.pan if link == "pan" else party.pan
            update["gstin"] = build_gstin(party.state_code, pan or g.factory.pan("P"))
            update["pan"] = pan
        party = party.model_copy(update=update)
        vendor = g.add_vendor(item, party=party)
        vendor.yearly = 0
        g.label(
            "GHOST_VENDOR",
            None,
            target=FlagTarget.PARTY,
            target_id=party.party_id,
            related=(emp.employee_id,),
            note=f"Shares {link} with employee {emp.employee_id}",
        )
        start = g.calendar.sample(g.rng)
        for k in range(g.rng.randint(6, 12)):
            d = g.clamp(g.calendar.next_working(start + timedelta(30 * k + g.rng.randint(-4, 4))))
            if d >= g.end:
                break
            inv = g.purchase_invoice(vendor, d, g.lognormal_paise(10.4, 0.35))
            if emp.employee_id in g.masters.makers:
                inv.created_by = emp.employee_id
            pay = g.payment(inv, d + timedelta(g.rng.randint(1, 7)))
            c.mark(inv.voucher_id, pay.voucher_id)
            for vid in (inv.voucher_id, pay.voucher_id):
                g.label("GHOST_VENDOR", vid, related=(emp.employee_id,))
        c.touched_parties.add(party.party_id)


# ---------------------------------------------------------------------- statistical


def rsf_outliers(c: _Ctx) -> None:
    """One bill many times larger than the vendor's next-largest."""
    g = c.g
    vendors = c.free_vendors(6, lambda d: not d.is_rcm, max_invoices=80)
    for party_id in g.rng.sample(vendors, min(len(vendors), c.count("RSF_OUTLIER"))):
        invoices = sorted(
            g.purchases_of(party_id), key=lambda d: sum(x.taxable_paise for x in d.lines)
        )
        second = sum(x.taxable_paise for x in invoices[-1].lines)
        victim = g.rng.choice(invoices[:-1])
        _set_taxable(g, victim, int(second * g.rng.uniform(8, 15)))
        c.mark(victim.voucher_id)
        g.label(
            "RSF_OUTLIER", victim.voucher_id, note="Largest bill far above the vendor's usual range"
        )


def fabricated_amounts(c: _Ctx) -> None:
    """Made-up amounts: flat leading digits and last two digits stuck on 00/50/95/99."""
    g = c.g
    vendors = c.free_vendors(15, max_invoices=80)
    for party_id in g.rng.sample(vendors, min(len(vendors), c.count("FABRICATED_AMOUNTS", 20))):
        for inv in g.purchases_of(party_id):
            rupees = g.rng.randint(100, 999) * 100
            tail = g.rng.choice([0, 50, 95, 99]) if g.rng.random() < 0.7 else g.rng.randint(0, 99)
            _set_taxable(g, inv, (rupees + tail) * 100)
            c.mark(inv.voucher_id)
            g.label("FABRICATED_AMOUNTS", inv.voucher_id)
        c.touched_parties.add(party_id)
        g.label("FABRICATED_AMOUNTS", None, target=FlagTarget.PARTY, target_id=party_id)


# ---------------------------------------------------------------------- GST


def gst_errors(c: _Ctx) -> None:
    """Wrong tax split, a rate that does not exist on the date, or wrong tax amount."""
    g = c.g
    pool = c.free_purchases(registered=True, rcm=False, taxable_only=True)
    pool = [d for d in pool if all(x.rate > 0 for x in d.lines)]
    g.rng.shuffle(pool)
    sales = [
        d
        for d in g.drafts.values()
        if d.voucher_type is VoucherType.SALES_INVOICE
        and d.voucher_id not in c.touched
        and all(x.supply_type is SupplyType.TAXABLE and x.rate > 0 for x in d.lines)
    ]
    g.rng.shuffle(sales)
    plan = [
        ("GST_SPLIT_ERROR", c.count("GST_SPLIT_ERROR")),
        ("GST_RATE_ERROR", c.count("GST_RATE_ERROR")),
        ("GST_AMOUNT_ERROR", c.count("GST_AMOUNT_ERROR")),
    ]
    for kind, n in plan:
        for _ in range(n):
            source = sales if g.rng.random() < 0.3 and sales else pool
            if not source:
                break
            inv = source.pop()
            spec = inv.lines[0]
            if kind == "GST_SPLIT_ERROR":
                supplier = (
                    inv.party_state
                    if inv.voucher_type is VoucherType.PURCHASE_INVOICE
                    else g.company_state
                )
                intra = supplier == (inv.place_of_supply or g.company_state)
                for s in inv.lines:
                    s.tax_mode = "force_igst" if intra else "force_split"
                note = (
                    "IGST charged on intra-state supply"
                    if intra
                    else "CGST+SGST on inter-state supply"
                )
            elif kind == "GST_RATE_ERROR":
                post = inv.doc_date >= date(2025, 9, 22)
                spec.rate = Decimal(g.rng.choice(["12", "15"]) if post else "15")
                note = f"Rate {spec.rate}% not valid on {inv.doc_date}"
            else:
                spec.tax_error_factor = Decimal(
                    str(round(1 + g.rng.choice([-1, 1]) * g.rng.uniform(0.04, 0.12), 3))
                )
                note = "Tax amount does not equal taxable value × rate"
            g.sync_payments(inv)
            c.mark(inv.voucher_id)
            g.label(kind, inv.voucher_id, note=note)


def invalid_gstins(c: _Ctx) -> None:
    """Vendor master carries a GSTIN with a wrong checksum."""
    g = c.g
    vendors = [p for p in c.free_vendors(3, max_invoices=10) if g.vendor_by_party[p].party.gstin]
    for party_id in g.rng.sample(vendors, min(len(vendors), c.count("INVALID_GSTIN", 8))):
        vendor = g.vendor_by_party[party_id]
        good = vendor.party.gstin or ""
        last = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        bad = good[:14] + g.rng.choice([ch for ch in last if ch != good[14]])
        vendor.party = vendor.party.model_copy(update={"gstin": bad})
        g.true_gstins[party_id] = good
        for d in g.drafts.values():
            if d.party_id == party_id:
                d.party_gstin = bad
                if d.voucher_type is VoucherType.PURCHASE_INVOICE:
                    c.mark(d.voucher_id)
                    g.label("INVALID_GSTIN", d.voucher_id)
        c.touched_parties.add(party_id)
        g.label(
            "INVALID_GSTIN",
            None,
            target=FlagTarget.PARTY,
            target_id=party_id,
            note="Checksum character mistyped in vendor master",
        )


def missing_in_2b(c: _Ctx) -> None:
    """Registered-vendor bill that never appears in GSTR-2B (vendor did not file)."""
    g = c.g
    pool = c.free_purchases(registered=True, rcm=False, taxable_only=True)
    pool = [d for d in pool if any(x.itc_category not in {ItcCategory.BLOCKED} for x in d.lines)]
    for inv in g.rng.sample(pool, min(len(pool), c.count("MISSING_IN_2B"))):
        g.gstr2b_excluded.add(inv.voucher_id)
        c.mark(inv.voucher_id)
        g.label("MISSING_IN_2B", inv.voucher_id, note="ITC claimed but not reflected in GSTR-2B")


def itc_180_unpaid(c: _Ctx) -> None:
    """Old bill never paid: ITC must be reversed after 180 days (Rule 37)."""
    g = c.g
    cutoff = g.end - timedelta(200)
    pool = [
        d
        for d in c.free_purchases(registered=True, rcm=False)
        if d.posting_date < cutoff and len(g.payment_for.get(d.voucher_id, [])) == 1
    ]
    for inv in g.rng.sample(pool, min(len(pool), c.count("ITC_180_UNPAID"))):
        for pid in g.payment_for.pop(inv.voucher_id):
            g.drafts.pop(pid, None)
        c.mark(inv.voucher_id)
        g.label("ITC_180_UNPAID", inv.voucher_id, note="Unpaid more than 180 days after invoice")


# ---------------------------------------------------------------------- timing


def off_hours(c: _Ctx) -> None:
    """Postings in the middle of the night, sometimes on a Sunday or holiday."""
    g = c.g
    pool = [
        d
        for d in g.drafts.values()
        if (
            d.voucher_type
            in {VoucherType.PURCHASE_INVOICE, VoucherType.PAYMENT, VoucherType.JOURNAL}
            and d.voucher_id not in c.touched
            and d.voucher_id not in c.recurring_ids
            and d.link_id is None
        )
        or (d.voucher_type is VoucherType.PAYMENT and d.voucher_id not in c.touched)
    ]
    holidays = sorted(h for h in g.holidays if g.start <= h <= g.end)
    for d in g.rng.sample(pool, min(len(pool), c.count("OFF_HOURS_POSTING"))):
        d.posting_time = time(
            g.rng.choice([0, 1, 2, 3, 4, 23]), g.rng.randint(0, 59), g.rng.randint(0, 59)
        )
        note = "Posted outside business hours"
        if g.rng.random() < 0.3:
            if holidays and g.rng.random() < 0.5:
                day = g.rng.choice(holidays)
            else:
                day = d.posting_date + timedelta(6 - d.posting_date.weekday())
            if day <= g.end and (d.invoice_date is None or d.invoice_date <= day):
                d.posting_date = day
                note += " on a non-working day"
        c.mark(d.voucher_id)
        g.label("OFF_HOURS_POSTING", d.voucher_id, note=note)


# ---------------------------------------------------------------------- recurring


def recurring_anomalies(c: _Ctx) -> None:
    """Amount creep, date drift and double billing inside recurring series."""
    g = c.g
    escalations = {x.voucher_id for x in g.labels if x.kind == "RENT_ESCALATION"}
    monthly = [s for s in g.recurring if s.template.period_days < 60 and len(s.invoice_ids) >= 10]
    g.rng.shuffle(monthly)

    for series in monthly[: max(1, c.count("REC_AMOUNT_CREEP", 6))]:
        ids = series.invoice_ids
        k = g.rng.randint(len(ids) // 3, len(ids) - 4)
        if g.drafts[ids[k]].doc_date.month == 4:
            k += 1
        factor = g.rng.uniform(1.15, 1.30)
        for vid in ids[k:]:
            inv = g.drafts[vid]
            _set_taxable(
                g, inv, round(sum(x.taxable_paise for x in inv.lines) * factor / 100) * 100
            )
            c.mark(vid)
            g.label(
                "REC_AMOUNT_CREEP",
                vid,
                related=(ids[k - 1],),
                note=f"Jumped {round((factor - 1) * 100)}% from baseline",
            )
        series.invoice_ids = ids[:k]  # later anomalies use the untouched part
        # An April escalation on top of a crept amount is no longer a clean legit case.
        crept = set(ids[k:])
        g.labels = [
            x for x in g.labels if not (x.kind == "RENT_ESCALATION" and x.voucher_id in crept)
        ]

    candidates = [
        (s, vid)
        for s in g.recurring
        for vid in s.invoice_ids[2:-1]
        if vid not in c.touched and vid not in escalations
    ]
    g.rng.shuffle(candidates)
    for series, vid in candidates[: c.count("REC_DATE_DRIFT")]:
        inv = g.drafts[vid]
        day = g.rng.randint(20, 27)
        moved = inv.doc_date.replace(day=day)
        if moved > g.end:
            continue
        inv.invoice_date = moved
        inv.posting_date = moved if moved.weekday() != 6 else moved + timedelta(1)
        for pid in g.payment_for.get(vid, []):
            g.drafts[pid].posting_date = g.clamp(inv.posting_date + timedelta(g.rng.randint(0, 3)))
        c.mark(vid)
        g.label(
            "REC_DATE_DRIFT",
            vid,
            note=f"Usually billed days {series.template.window}, posted on day {day}",
        )

    candidates = [(s, vid) for s, vid in candidates if vid not in c.touched]
    for series, vid in candidates[: c.count("REC_DOUBLE_BILLING")]:
        inv = g.drafts[vid]
        dup = _clone(g, inv)
        dup.invoice_no = g.vendor_invoice_no(series.vendor, inv.doc_date)
        d = inv.doc_date + timedelta(g.rng.randint(3, 12))
        if d.month != inv.doc_date.month or d > g.end:
            d = inv.doc_date + timedelta(1)
        dup.invoice_date = d
        dup.posting_date = d if d.weekday() != 6 else d + timedelta(1)
        if dup.posting_date.month != inv.doc_date.month:
            g.drafts.pop(dup.voucher_id)
            continue
        c.mark(vid, dup.voucher_id)
        g.label(
            "REC_DOUBLE_BILLING",
            dup.voucher_id,
            related=(vid,),
            note="Second bill in the same month",
        )
        if pay := _clone_payment(g, inv, dup, g.rng.randint(0, 3)):
            c.mark(pay.voucher_id)
            g.label("REC_DOUBLE_BILLING", pay.voucher_id, related=(vid,))


# ---------------------------------------------------------------------- approvals


def sod_violations(c: _Ctx) -> None:
    """Maker approves their own entry."""
    g = c.g
    pool = [
        d
        for d in g.drafts.values()
        if d.voucher_type in {VoucherType.PURCHASE_INVOICE, VoucherType.PAYMENT}
        and d.voucher_id not in c.touched
        and d.created_by
    ]
    for d in g.rng.sample(pool, min(len(pool), c.count("SOD_VIOLATION"))):
        d.approved_by = d.created_by
        c.mark(d.voucher_id)
        g.label("SOD_VIOLATION", d.voucher_id, note="created_by == approved_by")


def approval_limit_breaches(c: _Ctx) -> None:
    """Large bill approved by someone whose limit is lower."""
    g = c.g
    juniors = [e.employee_id for e in g.masters.employees if e.role == "Senior Accountant"]
    top_limit = int(g.cfg.audit.limit_values[1]) * 100
    pool = [
        d
        for d in g.drafts.values()
        if d.voucher_type in {VoucherType.PURCHASE_INVOICE, VoucherType.PAYMENT}
        and d.voucher_id not in c.touched
        and g.amount(d) >= top_limit
    ]
    for d in g.rng.sample(pool, min(len(pool), c.count("APPROVAL_LIMIT_BREACH"))):
        d.approved_by = g.rng.choice(juniors)
        c.mark(d.voucher_id)
        g.label("APPROVAL_LIMIT_BREACH", d.voucher_id, note="Approver's limit is below the amount")


def approval_collusion(c: _Ctx) -> None:
    """One manager approves every bill of one vendor, outside normal rotation."""
    g = c.g
    managers = [e.employee_id for e in g.masters.employees if e.role == "Finance Manager"]
    limit = int(g.cfg.audit.limit_values[1]) * 100
    vendors = c.free_vendors(12, lambda d: g.amount(d) < limit)
    vendors = [p for p in vendors if all(g.amount(d) < limit for d in g.purchases_of(p))]
    for party_id in g.rng.sample(vendors, min(len(vendors), c.count("APPROVAL_COLLUSION", 18))):
        approver = g.rng.choice(managers)
        for inv in g.purchases_of(party_id):
            if inv.voucher_id in c.touched:
                continue
            inv.approved_by = approver
            c.mark(inv.voucher_id)
            g.label("APPROVAL_COLLUSION", inv.voucher_id, related=(approver,))
        c.touched_parties.add(party_id)
        g.label(
            "APPROVAL_COLLUSION",
            None,
            target=FlagTarget.PARTY,
            target_id=party_id,
            related=(approver,),
            note=f"All bills approved by {approver}",
        )


# ---------------------------------------------------------------------- sequence


def _sales_series(g: LedgerGenerator) -> dict[str, list[Draft]]:
    series: dict[str, list[Draft]] = defaultdict(list)
    for d in g.drafts.values():
        if d.voucher_type is VoucherType.SALES_INVOICE and not d.deleted:
            series[d.voucher_no.rsplit("/", 1)[0]].append(d)
    for items in series.values():
        items.sort(key=lambda d: d.voucher_no)
    return series


def backdated_sequence(c: _Ctx) -> None:
    """A later-numbered sales invoice dated before earlier numbers."""
    g = c.g
    series = _sales_series(g)
    keys = list(series)
    for _ in range(c.count("BACKDATED_SEQUENCE")):
        items = series[g.rng.choice(keys)]
        i = g.rng.randint(5, len(items) - 1)
        inv = items[i]
        if inv.voucher_id in c.touched:
            continue
        fy_start = date(2000 + int(inv.voucher_no.split("/")[1][:2]), 4, 1)
        earlier = max(items[i - 4].doc_date - timedelta(g.rng.randint(1, 10)), fy_start)
        if earlier >= inv.doc_date:
            continue
        inv.invoice_date = inv.posting_date = earlier
        c.mark(inv.voucher_id)
        g.label(
            "BACKDATED_SEQUENCE",
            inv.voucher_id,
            related=(items[i - 4].voucher_id,),
            note=f"{inv.voucher_no} dated before {items[i - 4].voucher_no}",
        )


def voucher_gaps(c: _Ctx) -> None:
    """Sales invoice numbers that are missing from the series."""
    g = c.g
    linked: dict[str, list[str]] = defaultdict(list)
    for d in g.drafts.values():
        if d.link_id:
            linked[d.link_id].append(d.voucher_id)
    candidates = [
        (items[i], items[i + 1])
        for items in _sales_series(g).values()
        for i in range(1, len(items) - 1)
        if not linked[items[i].voucher_id]
    ]
    g.rng.shuffle(candidates)
    made = 0
    for gone, nxt in candidates:
        if made >= c.count("VOUCHER_GAP"):
            break
        if {gone.voucher_id, nxt.voucher_id} & c.touched or gone.deleted or nxt.deleted:
            continue
        gone.deleted = True
        c.mark(gone.voucher_id, nxt.voucher_id)
        g.label(
            "VOUCHER_GAP", nxt.voucher_id, note=f"{gone.voucher_no} missing before {nxt.voucher_no}"
        )
        made += 1


# ---------------------------------------------------------------------- phases


def inject_before_numbering(g: LedgerGenerator) -> None:
    """Injectors that change amounts, parties or dates."""
    c = _Ctx(g)
    g._anomaly_ctx = c  # type: ignore[attr-defined]
    for fn in (
        exact_duplicates,
        fuzzy_duplicates,
        shared_bank_vendors,
        threshold_splitting,
        round_number_vendors,
        ghost_vendors,
        rsf_outliers,
        fabricated_amounts,
        recurring_anomalies,
        gst_errors,
        invalid_gstins,
        missing_in_2b,
        itc_180_unpaid,
        off_hours,
    ):
        fn(c)


def inject_after_approvals(g: LedgerGenerator) -> None:
    """Injectors that override approvers."""
    c: _Ctx = g._anomaly_ctx  # type: ignore[attr-defined]
    for fn in (sod_violations, approval_limit_breaches, approval_collusion):
        fn(c)


def inject_after_numbering(g: LedgerGenerator) -> None:
    """Injectors that need final voucher numbers."""
    c: _Ctx = g._anomaly_ctx  # type: ignore[attr-defined]
    backdated_sequence(c)
    voucher_gaps(c)


__all__ = [
    "SHARES",
    "LabelKind",
    "inject_after_approvals",
    "inject_after_numbering",
    "inject_before_numbering",
]
