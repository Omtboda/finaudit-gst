"""Tally Prime / ERP 9 XML voucher export adapter.

Debits are negative ``AMOUNT`` values (``ISDEEMEDPOSITIVE=Yes``). Ledger rows appear as
``ALLLEDGERENTRIES.LIST`` or ``LEDGERENTRIES.LIST``; invoice-view vouchers put the sales or
purchase ledger under ``ALLINVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST``. Approver
and alteration time are read from common ``UDF:`` tags when present.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import datetime, time
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from audit_engine.domain.enums import Direction, SourceSystem, VoucherType
from audit_engine.domain.models import Client, Party, Voucher
from audit_engine.domain.money import AmountParseError, parse_amount
from audit_engine.domain.states import resolve_state
from audit_engine.ingestion.adapters._common import (
    PartyBook,
    default_pos,
    is_foreign,
    map_voucher_type,
    stable_id,
)
from audit_engine.ingestion.base import IngestResult, QuarantineRow, clean_text, parse_date
from audit_engine.ingestion.ledger_fold import LedgerClassifier, LedgerEntry, fold_entries

SOURCE = "tally_xml"
_BALANCE_TOLERANCE = Decimal("1.00")


def _local(tag: str) -> str:
    """Tag without namespace or prefix: ``{TallyUDF}APPROVEDBY`` -> ``APPROVEDBY``."""
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1].upper()


def _children(el: ET.Element) -> dict[str, str]:
    out: dict[str, str] = {}
    for child in el:
        name = _local(child.tag)
        if child.text and child.text.strip() and name not in out:
            out[name] = child.text.strip()
    return out


def _entries(vch: ET.Element) -> list[LedgerEntry]:
    entries: list[LedgerEntry] = []
    for el in vch.iter():
        name = _local(el.tag)
        if name not in {
            "ALLLEDGERENTRIES.LIST",
            "LEDGERENTRIES.LIST",
            "ACCOUNTINGALLOCATIONS.LIST",
        }:
            continue
        fields = _children(el)
        ledger = fields.get("LEDGERNAME")
        if not ledger or "AMOUNT" not in fields:
            continue
        amount = parse_amount(fields["AMOUNT"])
        refs = tuple(
            text
            for bill in el
            if _local(bill.tag) == "BILLALLOCATIONS.LIST"
            for text in [_children(bill).get("NAME")]
            if text
        )
        entries.append(
            LedgerEntry(
                ledger=ledger,
                debit=-amount if amount < 0 else Decimal(0),
                credit=amount if amount > 0 else Decimal(0),
                is_party=fields.get("ISPARTYLEDGER", "").lower() == "yes",
                hsn_sac=fields.get("GSTHSNSACCODE"),
                bill_refs=refs,
            )
        )
    return entries


def iter_vouchers(path: Path) -> Iterator[ET.Element]:
    """Stream ``VOUCHER`` elements without loading the whole file."""
    for _, el in ET.iterparse(path, events=("end",)):
        if _local(el.tag) == "VOUCHER":
            yield el
            el.clear()


def load(
    path: Path,
    client: Client,
    *,
    parties: list[Party] | None = None,
    company_gstin: str | None = None,
    classifier: LedgerClassifier | None = None,
) -> IngestResult:
    """Read a Tally XML export for ``client``."""
    result = IngestResult(source=SOURCE, client_id=client.client_id)
    book = PartyBook(parties or [])
    classifier = classifier or LedgerClassifier()
    gstin = company_gstin or client.primary_gstin
    for vch in iter_vouchers(Path(path)):
        fields = _children(vch)
        ref = " ".join(fields.get(k, "?") for k in ("VOUCHERTYPENAME", "VOUCHERNUMBER", "DATE"))
        try:
            voucher = _build(vch, fields, client, gstin, book, classifier, result)
        except (ValueError, AmountParseError, ValidationError) as exc:
            result.quarantine.append(
                QuarantineRow(SOURCE, ref, str(exc).splitlines()[0], dict(fields))
            )
            continue
        if voucher is not None:
            result.vouchers.append(voucher)
    return result


def _build(  # noqa: PLR0917
    vch: ET.Element,
    fields: dict[str, str],
    client: Client,
    gstin: str,
    book: PartyBook,
    classifier: LedgerClassifier,
    result: IngestResult,
) -> Voucher | None:
    raw_type = fields.get("VOUCHERTYPENAME") or vch.attrib.get("VCHTYPE", "")
    vtype = map_voucher_type(raw_type)
    if vtype is None:
        result.warnings.append(f"skipped non-accounting voucher type {raw_type!r}")
        return None
    posting = parse_date(fields.get("DATE"))
    if posting is None:
        raise ValueError("voucher has no DATE")
    number = fields.get("VOUCHERNUMBER")
    if not number:
        raise ValueError("voucher has no VOUCHERNUMBER")
    entries = _entries(vch)
    if not entries:
        raise ValueError("voucher has no ledger entries")
    debit = sum((e.debit for e in entries), Decimal(0))
    credit = sum((e.credit for e in entries), Decimal(0))
    if abs(debit - credit) > _BALANCE_TOLERANCE:
        raise ValueError(f"debits {debit} and credits {credit} do not balance")

    party_name = clean_text(fields.get("PARTYLEDGERNAME"))
    party = book.get(party_name)
    pos = resolve_state(fields.get("PLACEOFSUPPLY"))
    direction = {
        VoucherType.SALES_INVOICE: Direction.OUTWARD,
        VoucherType.CREDIT_NOTE: Direction.OUTWARD,
        VoucherType.PURCHASE_INVOICE: Direction.INWARD,
        VoucherType.DEBIT_NOTE: Direction.INWARD,
    }.get(vtype, Direction.NONE)
    pos = default_pos(direction, client, party, pos)
    folded = fold_entries(
        entries, vtype, classifier=classifier, party_ledger=party_name, foreign_pos=is_foreign(pos)
    )
    result.warnings += [f"{number}: {w}" for w in folded.warnings]

    reference = clean_text(fields.get("REFERENCE"))
    ref_date = parse_date(fields.get("REFERENCEDATE"))
    invoice_no, invoice_date = None, None
    original_no, original_date = None, None
    if vtype in {VoucherType.PURCHASE_INVOICE, VoucherType.DEBIT_NOTE}:
        invoice_no, invoice_date = reference, ref_date or posting
    elif vtype in {VoucherType.SALES_INVOICE, VoucherType.CREDIT_NOTE}:
        invoice_no, invoice_date = number, posting
        if vtype is VoucherType.CREDIT_NOTE:
            original_no, original_date = reference, ref_date
    elif folded.bill_refs:
        invoice_no = folded.bill_refs[0]

    altered = fields.get("ALTEREDON")
    entry_time = fields.get("ENTRYTIME")
    party_gstin = clean_text(fields.get("PARTYGSTIN")) or (party.gstin if party else None)
    return Voucher(
        client_id=client.client_id,
        voucher_id=fields.get("GUID")
        or vch.attrib.get("REMOTEID")
        or stable_id("TX", raw_type, number, posting),
        source=SourceSystem.TALLY,
        company_gstin=gstin,
        voucher_type=vtype,
        direction=direction,
        voucher_no=number,
        posting_date=posting,
        posting_time=time.fromisoformat(entry_time) if entry_time else None,
        invoice_no=invoice_no,
        invoice_date=invoice_date,
        party_id=party.party_id if party else None,
        party_name=party_name,
        party_gstin=party_gstin,
        place_of_supply=pos,
        is_rcm=folded.is_rcm,
        is_reversal=False,
        is_cancelled=fields.get("ISCANCELLED", "No").lower() == "yes",
        has_line_detail=folded.has_line_detail,
        amount=folded.amount,
        payment_mode=folded.payment_mode,
        tds_section=folded.tds_section,
        tds_amount=folded.tds_amount,
        irn=clean_text(fields.get("IRN")),
        altered_at=datetime.fromisoformat(altered) if altered else None,
        original_invoice_no=original_no,
        original_invoice_date=original_date,
        created_by=clean_text(fields.get("ENTEREDBY")),
        approved_by=clean_text(fields.get("APPROVEDBY")),
        narration=clean_text(fields.get("NARRATION")),
        lines=tuple(folded.lines),
    )
