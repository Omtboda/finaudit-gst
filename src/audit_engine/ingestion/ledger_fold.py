"""Turn double-entry ledger lines (Tally) into a canonical voucher header and lines.

Tally records a purchase as: party Cr, purchase ledger Dr, input CGST/SGST Dr, maybe TDS
Cr. The canonical model needs taxable value, rate and tax per line. This module
classifies each ledger by name and folds them:

* Tax ledgers carry the rate in their name (``Input CGST @ 9%``). One rate on the voucher:
  every GL line gets that rate and tax is shared out by taxable value. Several rates: a
  GL line is matched to the rate whose implied taxable value (tax / rate) it equals.
* TDS ledgers give the deduction; bank/cash ledgers give the payment mode.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from audit_engine.domain.enums import Direction, ItcCategory, PaymentMode, SupplyType, VoucherType
from audit_engine.domain.models import VoucherLine
from audit_engine.domain.money import round_paise

_RATE_RE = re.compile(r"@\s*(\d+(?:\.\d+)?)\s*%")
_ZERO = Decimal(0)


class LedgerKind(StrEnum):
    """Role of a ledger inside a voucher."""

    PARTY = "PARTY"
    CGST = "CGST"
    SGST = "SGST"
    IGST = "IGST"
    CESS = "CESS"
    RCM_PAYABLE = "RCM_PAYABLE"
    TDS = "TDS"
    BANK = "BANK"
    CASH = "CASH"
    ROUND_OFF = "ROUND_OFF"
    GL = "GL"


@dataclass(frozen=True)
class LedgerClassifier:
    """Regex rules for ledger names; defaults suit common Tally charts of accounts."""

    rcm: tuple[str, ...] = (r"(?i)rcm|reverse charge",)
    cgst: tuple[str, ...] = (r"(?i)\bcgst\b", r"(?i)central tax")
    sgst: tuple[str, ...] = (r"(?i)\bsgst\b", r"(?i)\butgst\b", r"(?i)state tax")
    igst: tuple[str, ...] = (r"(?i)\bigst\b", r"(?i)integrated tax")
    cess: tuple[str, ...] = (r"(?i)\bcess\b",)
    tds: tuple[str, ...] = (r"(?i)\btds\b", r"(?i)tax deducted")
    cash: tuple[str, ...] = (r"(?i)^cash\b", r"(?i)cash in hand", r"(?i)petty cash")
    bank: tuple[str, ...] = (r"(?i)\bbank\b", r"(?i)\ba/c\b.*\bcurrent\b", r"(?i)\bod a/c\b")
    round_off: tuple[str, ...] = (r"(?i)round(ing)?\s*off",)

    def classify(self, name: str, *, is_party: bool) -> LedgerKind:
        """Kind of ledger ``name``."""
        if is_party:
            return LedgerKind.PARTY
        checks = [
            (self.rcm, LedgerKind.RCM_PAYABLE),
            (self.tds, LedgerKind.TDS),
            (self.cess, LedgerKind.CESS),
            (self.cgst, LedgerKind.CGST),
            (self.sgst, LedgerKind.SGST),
            (self.igst, LedgerKind.IGST),
            (self.cash, LedgerKind.CASH),
            (self.bank, LedgerKind.BANK),
            (self.round_off, LedgerKind.ROUND_OFF),
        ]
        for patterns, kind in checks:
            if any(re.search(p, name) for p in patterns):
                return kind
        return LedgerKind.GL


@dataclass
class LedgerEntry:
    """One ledger row: positive ``debit`` or ``credit`` in rupees."""

    ledger: str
    debit: Decimal = _ZERO
    credit: Decimal = _ZERO
    is_party: bool = False
    hsn_sac: str | None = None
    bill_refs: tuple[str, ...] = ()

    @property
    def net(self) -> Decimal:
        """Debit minus credit."""
        return self.debit - self.credit


@dataclass
class FoldedVoucher:
    """Header facts and lines derived from ledger entries."""

    direction: Direction
    amount: Decimal
    lines: list[VoucherLine] = field(default_factory=list)
    is_rcm: bool = False
    tds_section: str | None = None
    tds_amount: Decimal | None = None
    payment_mode: PaymentMode | None = None
    party_ledger: str | None = None
    bill_refs: tuple[str, ...] = ()
    has_line_detail: bool = True
    warnings: list[str] = field(default_factory=list)


_DIRECTIONS = {
    VoucherType.SALES_INVOICE: Direction.OUTWARD,
    VoucherType.CREDIT_NOTE: Direction.OUTWARD,
    VoucherType.PURCHASE_INVOICE: Direction.INWARD,
    VoucherType.DEBIT_NOTE: Direction.INWARD,
}


def _rate_from_name(name: str) -> Decimal | None:
    match = _RATE_RE.search(name)
    return Decimal(match.group(1)) if match else None


def _tds_section(name: str) -> str | None:
    match = re.search(r"(?i)\b(19\d[A-Z]{0,2})(?:[_\s-]*(PROF|TECH|BUILDING))?", name)
    if not match:
        return None
    return match.group(1).upper() + (f"_{match.group(2).upper()}" if match.group(2) else "")


def fold_entries(
    entries: list[LedgerEntry],
    voucher_type: VoucherType,
    *,
    classifier: LedgerClassifier,
    party_ledger: str | None = None,
    foreign_pos: bool = False,
) -> FoldedVoucher:
    """Fold ledger entries into header amounts and rate-wise lines."""
    direction = _DIRECTIONS.get(voucher_type, Direction.NONE)
    kinds = [
        (
            e,
            classifier.classify(
                e.ledger,
                is_party=e.is_party or (party_ledger is not None and e.ledger == party_ledger),
            ),
        )
        for e in entries
    ]
    party = [e for e, k in kinds if k is LedgerKind.PARTY]
    money = [(e, k) for e, k in kinds if k in {LedgerKind.BANK, LedgerKind.CASH}]
    tds = [e for e, k in kinds if k is LedgerKind.TDS]
    gl = [e for e, k in kinds if k is LedgerKind.GL]
    taxes = [
        (e, k)
        for e, k in kinds
        if k in {LedgerKind.CGST, LedgerKind.SGST, LedgerKind.IGST, LedgerKind.CESS}
    ]
    rcm = any(k is LedgerKind.RCM_PAYABLE for _, k in kinds)

    out = FoldedVoucher(direction=direction, amount=_ZERO, is_rcm=rcm)
    out.party_ledger = party[0].ledger if party else party_ledger
    out.bill_refs = tuple(r for e in party for r in e.bill_refs)
    tds_amount = sum((abs(e.net) for e in tds), _ZERO)
    if tds:
        out.tds_amount = tds_amount
        out.tds_section = _tds_section(tds[0].ledger)
    elif voucher_type is VoucherType.PURCHASE_INVOICE:
        out.tds_amount = _ZERO
    if money:
        out.payment_mode = PaymentMode.CASH if money[0][1] is LedgerKind.CASH else PaymentMode.BANK

    party_total = sum((abs(e.net) for e in party), _ZERO)
    if voucher_type is VoucherType.PURCHASE_INVOICE:
        out.amount = party_total + tds_amount
    elif party:
        out.amount = party_total
    elif voucher_type is VoucherType.CONTRA:
        out.amount = sum((abs(e.net) for e, _ in money), _ZERO) / (2 if len(money) > 1 else 1)
    elif voucher_type is VoucherType.JOURNAL and gl:
        out.amount = entries[0].net
    else:
        out.amount = sum((e.debit for e in entries), _ZERO)

    if voucher_type not in _DIRECTIONS:
        if voucher_type is VoucherType.JOURNAL:
            # Keep every leg, signed, so reversals can be matched leg for leg.
            out.lines = [_plain_line(i, e, e.net) for i, e in enumerate(entries, start=1)]
        elif gl:
            out.lines = [_plain_line(1, gl[0], abs(gl[0].net))]
        return out
    out.lines = _gst_lines(gl, taxes, foreign_pos=foreign_pos, warnings=out.warnings)
    if not out.lines:
        out.has_line_detail = False
    return out


def _plain_line(no: int, entry: LedgerEntry, value: Decimal) -> VoucherLine:
    return VoucherLine(
        line_no=no,
        gl_account=entry.ledger,
        hsn_sac=entry.hsn_sac,
        supply_type=SupplyType.NON_GST,
        taxable_value=value,
        gst_rate=_ZERO,
    )


def _gst_lines(
    gl: list[LedgerEntry],
    taxes: Sequence[tuple[LedgerEntry, LedgerKind]],
    *,
    foreign_pos: bool,
    warnings: list[str],
) -> list[VoucherLine]:
    if not gl:
        return []
    # Group tax ledgers into rate buckets (full rate: CGST 9% + SGST 9% -> 18).
    buckets: dict[Decimal, dict[str, Decimal]] = {}
    for entry, kind in taxes:
        named = _rate_from_name(entry.ledger)
        if kind is LedgerKind.CESS:
            rate_key = Decimal(-1)
        elif named is None:
            rate_key = Decimal(-2)
        else:
            rate_key = named * 2 if kind in {LedgerKind.CGST, LedgerKind.SGST} else named
        bucket = buckets.setdefault(
            rate_key, {"cgst": _ZERO, "sgst": _ZERO, "igst": _ZERO, "cess": _ZERO}
        )
        bucket[kind.value.lower()] += abs(entry.net)
    cess_total = buckets.pop(Decimal(-1), {}).get("cess", _ZERO)
    unknown = buckets.pop(Decimal(-2), None)
    if unknown is not None:
        total_gl = sum((abs(e.net) for e in gl), _ZERO)
        unknown_tax = unknown["cgst"] + unknown["sgst"] + unknown["igst"]
        guessed = round_paise(unknown_tax / total_gl * 100) if total_gl else _ZERO
        warnings.append(f"tax ledger without a rate in its name; inferred {guessed}%")
        buckets.setdefault(guessed, {"cgst": _ZERO, "sgst": _ZERO, "igst": _ZERO, "cess": _ZERO})
        for key in ("cgst", "sgst", "igst"):
            buckets[guessed][key] += unknown[key]

    zero_supply = SupplyType.EXPORT_WITHOUT_PAYMENT if foreign_pos else SupplyType.TAXABLE
    if not buckets:
        return [
            VoucherLine(
                line_no=i,
                gl_account=e.ledger,
                hsn_sac=e.hsn_sac,
                supply_type=zero_supply,
                itc_category=ItcCategory.NOT_APPLICABLE,
                taxable_value=abs(e.net),
                gst_rate=_ZERO,
                cess=cess_total if i == 1 else _ZERO,
            )
            for i, e in enumerate(gl, start=1)
        ]
    if len(buckets) == 1:
        rate, tax = next(iter(buckets.items()))
        return _spread(gl, rate, tax, cess_total)

    # Several rates: match each GL line to the rate whose implied taxable value it equals.
    lines: list[VoucherLine] = []
    remaining = list(gl)
    for rate, tax in sorted(buckets.items()):
        implied = (tax["cgst"] + tax["sgst"] + tax["igst"]) * 100 / rate if rate else _ZERO
        match = next((e for e in remaining if abs(abs(e.net) - implied) <= 1), None)
        if match is not None:
            remaining.remove(match)
            lines += _spread([match], rate, tax, _ZERO)
        else:
            warnings.append(f"could not match a ledger to the {rate}% tax; line built from tax")
            proxy = LedgerEntry(
                remaining[0].ledger if remaining else gl[0].ledger, debit=round_paise(implied)
            )
            lines += _spread([proxy], rate, tax, _ZERO)
    for e in remaining:
        if all(e.ledger != x.gl_account for x in lines):
            lines.append(_plain_line(len(lines) + 1, e, abs(e.net)))  # renumbered below
    return [line.model_copy(update={"line_no": i}) for i, line in enumerate(lines, start=1)]


def _spread(
    gl: list[LedgerEntry], rate: Decimal, tax: dict[str, Decimal], cess: Decimal
) -> list[VoucherLine]:
    total = sum((abs(e.net) for e in gl), _ZERO)
    lines: list[VoucherLine] = []
    given = {k: _ZERO for k in ("cgst", "sgst", "igst")}
    for i, e in enumerate(gl, start=1):
        value = abs(e.net)
        last = i == len(gl)
        share = {
            k: (tax[k] - given[k])
            if last
            else round_paise(tax[k] * value / total if total else _ZERO)
            for k in given
        }
        for k in given:
            given[k] += share[k]
        lines.append(
            VoucherLine(
                line_no=i,
                gl_account=e.ledger,
                hsn_sac=e.hsn_sac,
                taxable_value=value,
                gst_rate=rate,
                cgst=share["cgst"],
                sgst=share["sgst"],
                igst=share["igst"],
                cess=cess if i == 1 else _ZERO,
            )
        )
    return lines
