"""Statutory-compliance data: TDS, payment modes, MSME terms, IRNs and edit times.

Normal data follows the rules exactly as the detectors read them; the ``inject_*``
functions then break them on purpose and label what they broke.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from audit_engine.domain.enums import PaymentMode, VoucherType
from audit_engine.domain.fy import fy_start_year
from audit_engine.synthetic.drafts import Draft

if TYPE_CHECKING:
    from audit_engine.synthetic.anomalies import _Ctx
    from audit_engine.synthetic.generator import LedgerGenerator

_INDIVIDUAL_PAN_TYPES = {"P", "H"}
_OUTWARD_GST = {VoucherType.SALES_INVOICE, VoucherType.CREDIT_NOTE, VoucherType.DEBIT_NOTE}


# ---------------------------------------------------------------------- masters


def mark_msme_vendors(g: LedgerGenerator, share: float = 0.12) -> None:
    """Flag a share of vendors as MSME (Udyam-registered)."""
    for vendor in g.masters.vendors:
        if g.rng.random() >= share:
            continue
        category = g.rng.choice(["MICRO", "MICRO", "SMALL", "MEDIUM"])
        district, serial = g.rng.randint(0, 99), g.rng.randint(0, 9_999_999)
        udyam = f"UDYAM-{vendor.party.state_code}-{district:02d}-{serial:07d}"
        vendor.party = vendor.party.model_copy(
            update={"is_msme": True, "msme_category": category, "udyam_no": udyam}
        )


def is_msme(g: LedgerGenerator, party_id: str | None) -> bool:
    """True for a micro or small vendor (s.43B(h) does not cover medium enterprises)."""
    vendor = g.vendor_by_party.get(party_id or "")
    return bool(
        vendor and vendor.party.is_msme and vendor.party.msme_category in {"MICRO", "SMALL"}
    )


# ---------------------------------------------------------------------- TDS


def tds_rate(g: LedgerGenerator, party_id: str | None, section_code: str) -> Decimal:
    """Rate in percent for this payee: individual/HUF, other, or no-PAN."""
    cfg = g.cfg.audit.compliance.tds
    section = next(s for s in cfg.sections if s.code == section_code)
    vendor = g.vendor_by_party.get(party_id or "")
    pan = vendor.party.pan if vendor else None
    if not pan:
        return cfg.no_pan_rate_pct
    return (
        section.rate_individual_pct if pan[3] in _INDIVIDUAL_PAN_TYPES else section.rate_other_pct
    )


def _rupees(paise: Decimal) -> int:
    """TDS is rounded to the nearest rupee (s.288B); result in paise."""
    return int((paise / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)) * 100


def apply_tds(g: LedgerGenerator) -> None:
    """Deduct TDS where due and make linked payments net of it.

    Due when a single bill crosses the single limit, the monthly limit, or when the
    payee's running total for the section in the FY crosses the annual limit (from
    that bill onwards).
    """
    cfg = g.cfg.audit.compliance.tds
    running: dict[tuple[str, str, int], Decimal] = defaultdict(Decimal)
    invoices = sorted(
        (
            d
            for d in g.drafts.values()
            if d.voucher_type is VoucherType.PURCHASE_INVOICE and not d.deleted and d.lines
        ),
        key=lambda d: (d.doc_date, d.voucher_id),
    )
    for inv in invoices:
        section = cfg.section_for(inv.lines[0].gl_account)
        inv.tds_section, inv.tds_paise = None, 0
        if section is None:
            continue
        rule = section.threshold_on(inv.doc_date)
        if rule is None:
            continue
        taxable = Decimal(sum(x.taxable_paise for x in inv.lines))
        key = (inv.party_id or "", section.code, fy_start_year(inv.doc_date))
        running[key] += taxable
        due = (
            (rule.single_inr is not None and taxable > rule.single_inr * 100)
            or (rule.monthly_inr is not None and taxable > rule.monthly_inr * 100)
            or (rule.annual_inr is not None and running[key] > rule.annual_inr * 100)
        )
        if due:
            inv.tds_section = section.code
            inv.tds_paise = _rupees(taxable * tds_rate(g, inv.party_id, section.code) / 100)
    for inv in invoices:
        net_payments(g, inv)


def net_payments(g: LedgerGenerator, inv: Draft) -> None:
    """Set linked payments so they add up to the bill less TDS."""
    ids = [p for p in g.payment_for.get(inv.voucher_id, []) if p in g.drafts]
    if not ids:
        return
    payable = g.amount(inv) - (inv.tds_paise or 0)
    payments = [g.drafts[p] for p in ids]
    others = sum(p.amount_paise or 0 for p in payments[:-1])
    payments[-1].amount_paise = payable - others


# ---------------------------------------------------------------------- modes, IRN, edit times


def set_payment_modes(g: LedgerGenerator) -> None:
    """Bank by default; small payments and retail receipts are sometimes cash."""
    for d in g.drafts.values():
        if d.voucher_type in {VoucherType.PAYMENT, VoucherType.ADVANCE_PAID}:
            small = (d.amount_paise or 0) < 9_000_00
            d.payment_mode = (
                PaymentMode.CASH
                if small and g.rng.random() < 0.2
                else (PaymentMode.UPI if g.rng.random() < 0.1 else PaymentMode.BANK)
            )
        elif d.voucher_type is VoucherType.RECEIPT:
            retail = not d.party_gstin and (d.amount_paise or 0) < 50_000_00
            d.payment_mode = (
                PaymentMode.CASH if retail and g.rng.random() < 0.3 else PaymentMode.BANK
            )
        elif d.voucher_type is VoucherType.CONTRA:
            d.payment_mode = PaymentMode.CASH


def einvoice_applies(g: LedgerGenerator, d: date) -> bool:
    """Whether this client must e-invoice on ``d``."""
    limit = g.cfg.audit.compliance.einvoice.threshold_on(d)
    turnover = g.client.aggregate_turnover_inr
    return limit is not None and turnover is not None and turnover > limit


def needs_irn(g: LedgerGenerator, d: Draft) -> bool:
    """B2B, SEZ and export documents need an IRN when e-invoicing applies."""
    return (
        d.voucher_type in _OUTWARD_GST
        and (bool(d.party_gstin) or d.place_of_supply == "96")
        and einvoice_applies(g, d.doc_date)
    )


def assign_irns(g: LedgerGenerator) -> None:
    """64-character IRN hash for every document that needs one."""
    for d in g.drafts.values():
        if needs_irn(g, d):
            d.irn = hashlib.sha256(
                f"{g.company_gstin}|{d.voucher_no}|{d.doc_date}".encode()
            ).hexdigest()


def set_altered_at(g: LedgerGenerator) -> None:
    """Entry timestamp a few minutes after posting; a few genuine edits days later."""
    for d in g.drafts.values():
        base = datetime.combine(d.posting_date, d.posting_time or time(12, 0))
        d.altered_at = base + timedelta(minutes=g.rng.randint(0, 20))
    pool = [d for d in g.drafts.values() if not d.deleted]
    for d in g.rng.sample(pool, min(len(pool), g.n(400))):
        assert d.altered_at is not None
        d.altered_at += timedelta(days=g.rng.randint(1, 10), hours=g.rng.randint(0, 8))
        g.label("ROUTINE_ALTERATION", d.voucher_id, legit=True, note="Corrected within days")


# ---------------------------------------------------------------------- anomalies


def inject_tds(c: _Ctx) -> None:
    """TDS skipped, or deducted at a lower rate than the section requires."""
    g = c.g
    pool = [
        d
        for d in g.drafts.values()
        if d.voucher_type is VoucherType.PURCHASE_INVOICE
        and (d.tds_paise or 0) > 0
        and d.voucher_id not in c.touched
    ]
    g.rng.shuffle(pool)
    for inv in pool[: c.count("TDS_NOT_DEDUCTED")]:
        inv.tds_paise = 0
        inv.tds_section = None
        net_payments(g, inv)
        c.mark(inv.voucher_id)
        g.label("TDS_NOT_DEDUCTED", inv.voucher_id, note="TDS due but not deducted")
    for inv in pool[c.count("TDS_NOT_DEDUCTED") :][: c.count("TDS_SHORT_DEDUCTED")]:
        taxable = Decimal(sum(x.taxable_paise for x in inv.lines))
        correct = inv.tds_paise or 0
        wrong = (
            _rupees(taxable * Decimal("0.5") / 100) if correct > taxable * Decimal("0.006") else 0
        )
        if wrong >= correct:
            continue
        inv.tds_paise = wrong
        net_payments(g, inv)
        c.mark(inv.voucher_id)
        g.label(
            "TDS_SHORT_DEDUCTED", inv.voucher_id, note=f"{inv.tds_section} deducted at a lower rate"
        )


def inject_cash(c: _Ctx) -> None:
    """Cash expenses above ₹10,000 a day (some split into two) and big cash receipts."""
    g = c.g
    cash = g.cfg.audit.compliance.cash
    limit = int(cash.expense_limit_per_day_inr) * 100
    transport = cash.transporter_gl_keywords
    pool = [
        d
        for d in g.drafts.values()
        if d.voucher_type is VoucherType.PAYMENT
        and d.voucher_id not in c.touched
        and limit < (d.amount_paise or 0) < 100_000_00
        and d.link_id in g.drafts
        and not any(k in g.drafts[d.link_id].lines[0].gl_account.lower() for k in transport)
    ]
    g.rng.shuffle(pool)
    n = c.count("CASH_PAYMENT_OVER_LIMIT")
    for pay in pool[:n]:
        pay.payment_mode = PaymentMode.CASH
        c.mark(pay.voucher_id)
        if g.rng.random() < 0.3 and (pay.amount_paise or 0) < 2 * limit - 200:
            half = (pay.amount_paise or 0) // 2
            twin = g.add(Draft(**{**pay.__dict__, "voucher_id": g.new_id(), "amount_paise": half}))
            twin.lines = []
            pay.amount_paise = (pay.amount_paise or 0) - half
            g.payment_for[pay.link_id or ""].append(twin.voucher_id)
            c.mark(twin.voucher_id)
            g.label(
                "CASH_PAYMENT_OVER_LIMIT",
                twin.voucher_id,
                related=(pay.voucher_id,),
                note="Cash split into two same-day payments",
            )
            g.label(
                "CASH_PAYMENT_OVER_LIMIT",
                pay.voucher_id,
                related=(twin.voucher_id,),
                note="Cash split into two same-day payments",
            )
        else:
            g.label("CASH_PAYMENT_OVER_LIMIT", pay.voucher_id, note="Cash payment above ₹10,000")
    receipt_limit = int(cash.receipt_limit_inr) * 100
    receipts = [
        d
        for d in g.drafts.values()
        if d.voucher_type is VoucherType.RECEIPT
        and d.voucher_id not in c.touched
        and (d.amount_paise or 0) >= receipt_limit
    ]
    for rec in g.rng.sample(receipts, min(len(receipts), c.count("CASH_RECEIPT_OVER_LIMIT"))):
        rec.payment_mode = PaymentMode.CASH
        c.mark(rec.voucher_id)
        g.label("CASH_RECEIPT_OVER_LIMIT", rec.voucher_id, note="Cash receipt of ₹2 lakh or more")


def inject_msme_late(c: _Ctx) -> None:
    """MSME bills paid well after 45 days."""
    g = c.g
    days = g.cfg.audit.compliance.msme.payment_days
    pool = [
        d
        for d in g.drafts.values()
        if d.voucher_type is VoucherType.PURCHASE_INVOICE
        and is_msme(g, d.party_id)
        and d.voucher_id not in c.touched
        and len(g.payment_for.get(d.voucher_id, [])) == 1
        and (g.end - d.doc_date).days > days + 30
    ]
    for inv in g.rng.sample(pool, min(len(pool), c.count("MSME_LATE_PAYMENT"))):
        pay = g.drafts[g.payment_for[inv.voucher_id][0]]
        late = inv.doc_date + timedelta(g.rng.randint(days + 15, days + 120))
        late = min(late, g.end)
        pay.posting_date = g.calendar.next_working(late) if late < g.end else g.end
        c.mark(inv.voucher_id, pay.voucher_id)
        g.label(
            "MSME_LATE_PAYMENT",
            inv.voucher_id,
            related=(pay.voucher_id,),
            note=f"Paid {(pay.posting_date - inv.doc_date).days} days after invoice",
        )


def inject_missing_irn(c: _Ctx) -> None:
    """B2B invoices issued without an IRN although e-invoicing applies."""
    g = c.g
    pool = [
        d
        for d in g.drafts.values()
        if d.irn and d.voucher_type is VoucherType.SALES_INVOICE and d.voucher_id not in c.touched
    ]
    for d in g.rng.sample(pool, min(len(pool), c.count("EINVOICE_MISSING_IRN"))):
        d.irn = None
        c.mark(d.voucher_id)
        g.label("EINVOICE_MISSING_IRN", d.voucher_id, note="E-invoicing applies but no IRN")


def inject_backdated_alterations(c: _Ctx) -> None:
    """Entries edited months after posting, after returns would have been filed."""
    g = c.g
    pool = [
        d
        for d in g.drafts.values()
        if not d.deleted
        and d.voucher_id not in c.touched
        and d.voucher_type
        in {
            VoucherType.PURCHASE_INVOICE,
            VoucherType.SALES_INVOICE,
            VoucherType.PAYMENT,
            VoucherType.JOURNAL,
        }
    ]
    for d in g.rng.sample(pool, min(len(pool), c.count("BACKDATED_ALTERATION"))):
        days = g.rng.randint(45, 200)
        d.altered_at = datetime.combine(
            d.posting_date, time(g.rng.randint(10, 22), g.rng.randint(0, 59))
        ) + timedelta(days)
        c.mark(d.voucher_id)
        g.label("BACKDATED_ALTERATION", d.voucher_id, note=f"Altered {days} days after posting")
