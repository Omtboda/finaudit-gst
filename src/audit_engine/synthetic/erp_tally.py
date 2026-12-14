"""Tally-shaped outputs: XML voucher export, Day Book CSV and ledger master list.

Layouts follow public Tally Prime samples:

* XML: ``ENVELOPE/BODY/IMPORTDATA/REQUESTDATA/TALLYMESSAGE/VOUCHER`` with
  ``ALLLEDGERENTRIES.LIST`` rows; a debit is ``ISDEEMEDPOSITIVE=Yes`` with a negative
  ``AMOUNT``. Fields Tally has no native slot for (approver, last-altered time) are
  written as ``UDF:`` tags, the way firms usually add them.
* Day Book CSV: company/address/report/period lines, a header row, a quantity
  sub-header, then one row per ledger with the date only on a voucher's first row.
"""

from __future__ import annotations

import random
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd

from audit_engine.domain.enums import Direction, PaymentMode, VoucherType
from audit_engine.domain.models import Party, Voucher
from audit_engine.domain.money import format_inr
from audit_engine.domain.states import state_name

BANK_LEDGER = "HDFC Bank Current A/c"
CASH_LEDGER = "Cash"

TALLY_TYPES = {
    VoucherType.SALES_INVOICE: "Sales",
    VoucherType.PURCHASE_INVOICE: "Purchase",
    VoucherType.PAYMENT: "Payment",
    VoucherType.ADVANCE_PAID: "Payment",
    VoucherType.RECEIPT: "Receipt",
    VoucherType.JOURNAL: "Journal",
    VoucherType.CONTRA: "Contra",
    VoucherType.CREDIT_NOTE: "Credit Note",
    VoucherType.DEBIT_NOTE: "Debit Note",
}

Entry = tuple[str, Decimal, Decimal]  # ledger, debit, credit


def _tax_ledgers(v: Voucher, side: str) -> list[tuple[str, Decimal]]:
    out: list[tuple[str, Decimal]] = []
    for line in v.lines:
        for name, amt in (("CGST", line.cgst), ("SGST", line.sgst), ("IGST", line.igst)):
            if amt:
                share = line.gst_rate / 2 if name != "IGST" else line.gst_rate
                out.append((f"{side} {name} @ {share.normalize()}%", amt))
    return out


def tally_entries(v: Voucher) -> list[Entry]:
    """Ledger lines for one voucher, merged per ledger as Tally shows them."""
    merged: dict[str, list[Decimal]] = {}
    for ledger, dr, cr in _raw_entries(v):
        acc = merged.setdefault(ledger, [Decimal(0), Decimal(0)])
        acc[0] += dr
        acc[1] += cr
    return [(name, dr, cr) for name, (dr, cr) in merged.items()]


def _money_ledger(v: Voucher) -> str:
    return CASH_LEDGER if v.payment_mode is PaymentMode.CASH else BANK_LEDGER


def _raw_entries(v: Voucher) -> list[Entry]:  # noqa: PLR0911
    party = v.party_name or "Unknown"
    amount = abs(v.amount)
    zero = Decimal(0)
    t = v.voucher_type
    if t is VoucherType.PURCHASE_INVOICE:
        tds = v.tds_amount or zero
        rows: list[Entry] = [(x.gl_account, x.taxable_value, zero) for x in v.lines]
        rows += [(n, a, zero) for n, a in _tax_ledgers(v, "Input")]
        if v.is_rcm:
            rows += [
                (f"RCM Payable {n.split(' ', 1)[1]}", zero, a) for n, a in _tax_ledgers(v, "Input")
            ]
        if tds:
            rows.append((f"TDS Payable {v.tds_section}", zero, tds))
        return [(party, zero, amount - tds), *rows]
    if t is VoucherType.SALES_INVOICE:
        rows = [(x.gl_account, zero, x.taxable_value) for x in v.lines]
        rows += [(n, zero, a) for n, a in _tax_ledgers(v, "Output")]
        return [(party, amount, zero), *rows]
    if t is VoucherType.CREDIT_NOTE:
        rows = [(x.gl_account, x.taxable_value, zero) for x in v.lines]
        rows += [(n, a, zero) for n, a in _tax_ledgers(v, "Output")]
        return [(party, zero, amount), *rows]
    if t is VoucherType.DEBIT_NOTE:
        rows = [(x.gl_account, zero, x.taxable_value) for x in v.lines]
        rows += [(n, zero, a) for n, a in _tax_ledgers(v, "Input")]
        return [(party, amount, zero), *rows]
    if t in {VoucherType.PAYMENT, VoucherType.ADVANCE_PAID}:
        return [(party, amount, zero), (_money_ledger(v), zero, amount)]
    if t is VoucherType.RECEIPT:
        return [(_money_ledger(v), amount, zero), (party, zero, amount)]
    if t is VoucherType.CONTRA:
        return [(CASH_LEDGER, amount, zero), (BANK_LEDGER, zero, amount)]
    if v.lines:  # journals: signed legs, debit positive
        return [
            (x.gl_account, max(x.taxable_value, zero), max(-x.taxable_value, zero)) for x in v.lines
        ]
    return [("Suspense", amount, zero), ("Expenses Payable", zero, amount)]


# ---------------------------------------------------------------------- XML


def _sub(parent: ET.Element, tag: str, text: str | None) -> ET.Element:
    el = ET.SubElement(parent, tag)
    if text:
        el.text = text
    return el


def _ymd(d: date | None) -> str | None:
    return d.strftime("%Y%m%d") if d else None


def write_tally_xml(vouchers: Iterable[Voucher], path: Path, company_name: str) -> Path:
    """Tally Prime XML voucher export."""
    env = ET.Element("ENVELOPE")
    _sub(ET.SubElement(env, "HEADER"), "TALLYREQUEST", "Import Data")
    imp = ET.SubElement(ET.SubElement(env, "BODY"), "IMPORTDATA")
    desc = ET.SubElement(imp, "REQUESTDESC")
    _sub(desc, "REPORTNAME", "Vouchers")
    _sub(ET.SubElement(desc, "STATICVARIABLES"), "SVCURRENTCOMPANY", company_name)
    data = ET.SubElement(imp, "REQUESTDATA")
    for v in vouchers:
        msg = ET.SubElement(data, "TALLYMESSAGE", {"xmlns:UDF": "TallyUDF"})
        vch = ET.SubElement(
            msg,
            "VOUCHER",
            {
                "REMOTEID": v.voucher_id,
                "VCHTYPE": TALLY_TYPES.get(v.voucher_type, "Journal"),
                "ACTION": "Create",
            },
        )
        _sub(vch, "DATE", _ymd(v.posting_date))
        _sub(vch, "GUID", v.voucher_id)
        _sub(vch, "NARRATION", v.narration)
        _sub(vch, "VOUCHERTYPENAME", TALLY_TYPES.get(v.voucher_type, "Journal"))
        _sub(vch, "VOUCHERNUMBER", v.voucher_no)
        _sub(vch, "PARTYLEDGERNAME", v.party_name)
        _sub(vch, "PARTYGSTIN", v.party_gstin)
        _sub(vch, "PLACEOFSUPPLY", state_name(v.place_of_supply) if v.place_of_supply else None)
        if v.direction is Direction.INWARD:
            _sub(vch, "REFERENCE", v.invoice_no)
            _sub(vch, "REFERENCEDATE", _ymd(v.invoice_date))
        elif v.voucher_type is VoucherType.CREDIT_NOTE:
            _sub(vch, "REFERENCE", v.original_invoice_no)
            _sub(vch, "REFERENCEDATE", _ymd(v.original_invoice_date))
        _sub(vch, "ISCANCELLED", "Yes" if v.is_cancelled else "No")
        _sub(vch, "ISINVOICE", "Yes" if v.lines else "No")
        _sub(vch, "IRN", v.irn)
        _sub(vch, "ENTEREDBY", v.created_by)
        _sub(vch, "UDF:APPROVEDBY", v.approved_by)
        _sub(
            vch,
            "UDF:ALTEREDON",
            v.altered_at.isoformat(timespec="seconds") if v.altered_at else None,
        )
        if v.posting_time:
            _sub(vch, "UDF:ENTRYTIME", v.posting_time.isoformat(timespec="seconds"))
        hsn = {x.gl_account: x.hsn_sac for x in v.lines if x.hsn_sac}
        for ledger, dr, cr in tally_entries(v):
            entry = ET.SubElement(vch, "ALLLEDGERENTRIES.LIST")
            _sub(entry, "LEDGERNAME", ledger)
            _sub(entry, "ISDEEMEDPOSITIVE", "Yes" if dr > cr else "No")
            _sub(entry, "ISPARTYLEDGER", "Yes" if ledger == v.party_name else "No")
            _sub(entry, "AMOUNT", f"{(cr - dr):.2f}")
            if ledger in hsn:
                _sub(entry, "GSTHSNSACCODE", hsn[ledger])
            if ledger == v.party_name and v.invoice_no and v.direction is not Direction.NONE:
                bill = ET.SubElement(entry, "BILLALLOCATIONS.LIST")
                _sub(bill, "NAME", v.invoice_no)
                _sub(bill, "BILLTYPE", "New Ref")
            if ledger == v.party_name and v.direction is Direction.NONE and v.invoice_no:
                bill = ET.SubElement(entry, "BILLALLOCATIONS.LIST")
                _sub(bill, "NAME", v.invoice_no)
                _sub(bill, "BILLTYPE", "Agst Ref")
    ET.indent(env, space=" ")
    path.write_bytes(
        b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(env, encoding="utf-8")
    )
    return path


# ---------------------------------------------------------------------- Day Book


def _amt(value: Decimal) -> str:
    return "" if value == 0 else f"{abs(value):.2f}"


def write_tally_daybook(
    vouchers: list[Voucher], path: Path, rng: random.Random, company_name: str, address: str
) -> Path:
    """Day Book in detailed mode, with the header block Tally prints above the table."""
    start = min(v.posting_date for v in vouchers)
    end = max(v.posting_date for v in vouchers)
    head = [
        [company_name, "", "", "", "", ""],
        [address, "", "", "", "", ""],
        ["Day Book", "", "", "", "", ""],
        [f"{start:%-d-%b-%y} to {end:%-d-%b-%y}", "", "", "", "", ""],
        ["Date", "Particulars", "Vch Type", "Vch No.", "Debit Amount", "Credit Amount"],
        ["", "", "", "", "Inwards Qty", "Outwards Qty"],
    ]
    rows = list(head)
    for v in vouchers:
        for i, (ledger, dr, cr) in enumerate(tally_entries(v)):
            first = i == 0
            name = ledger
            if first and v.party_name and rng.random() < 0.05:
                name = f" {ledger.upper()} "  # stray spaces and caps, as in real exports
            rows.append(
                [
                    v.posting_date.strftime("%d-%b-%y") if first else "",
                    name,
                    TALLY_TYPES.get(v.voucher_type, "Journal") if first else "",
                    v.voucher_no.rsplit("/", 1)[-1].lstrip("0") if first else "",
                    _amt(dr),
                    _amt(cr),
                ]
            )
    pd.DataFrame(rows).to_csv(path, index=False, header=False)
    return path


def write_ledger_masters(parties: Iterable[Party], path: Path) -> Path:
    """Ledger master export ("List of Ledgers") with statutory details."""
    rows = [
        {
            "Name": p.name,
            "Under": "Sundry Creditors" if p.kind.value != "CUSTOMER" else "Sundry Debtors",
            "GSTIN/UIN": p.gstin or "",
            "PAN/IT No.": p.pan or "",
            "State": state_name(p.state_code),
            "Bank A/c No.": p.bank_account or "",
            "IFSC Code": p.ifsc or "",
            "Mobile No.": p.phone or "",
            "Address": p.address or "",
            "MSME Reg. No.": p.udyam_no or "",
            "Type of Enterprise": (p.msme_category or "").title(),
        }
        for p in parties
    ]
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


__all__ = [
    "format_inr",
    "tally_entries",
    "write_ledger_masters",
    "write_tally_daybook",
    "write_tally_xml",
]
