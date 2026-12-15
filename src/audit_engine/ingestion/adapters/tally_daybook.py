"""Tally Day Book export (CSV or Excel), detailed or condensed.

Real exports start with the company name, address, report title and period, then a
header row (``Date | Particulars | Vch Type | Vch No. | Debit Amount | Credit Amount``),
sometimes a quantity sub-header, then rows. In detailed mode every ledger of a voucher
has a row and only the first carries the date; in condensed mode there is one row per
voucher, so there is no GST split (``has_line_detail=False``). The Day Book carries no
GSTIN or supplier invoice number: those come from the ledger masters when supplied.
"""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import ValidationError

from audit_engine.domain.enums import Direction, SourceSystem, VoucherType
from audit_engine.domain.fy import financial_year
from audit_engine.domain.models import Client, Party, Voucher
from audit_engine.domain.money import AmountParseError
from audit_engine.ingestion.adapters._common import (
    PartyBook,
    default_pos,
    is_foreign,
    map_voucher_type,
    name_key,
    stable_id,
)
from audit_engine.ingestion.base import (
    IngestResult,
    QuarantineRow,
    SourceFormatError,
    clean_text,
    parse_date,
    parse_optional_amount,
)
from audit_engine.ingestion.ledger_fold import (
    LedgerClassifier,
    LedgerEntry,
    LedgerKind,
    fold_entries,
)

SOURCE = "tally_daybook"
_HEADER_ALIASES = {
    "date": ("date",),
    "particulars": ("particulars", "ledger"),
    "vch_type": ("vch type", "voucher type"),
    "vch_no": ("vch no.", "vch no", "voucher no", "voucher no."),
    "debit": ("debit amount", "debit", "dr"),
    "credit": ("credit amount", "credit", "cr"),
}
_STOP_WORDS = ("grand total", "total", "opening balance", "closing balance")


def _read(path: Path) -> pd.DataFrame:
    if path.suffix.lower() in {".xlsx", ".xls"}:
        return pd.read_excel(path, header=None, dtype=str)
    # Title lines above the header have their own, varying number of fields (an unquoted
    # address can hold commas), so read rows with the csv module and pad them.
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    width = max((len(r) for r in rows), default=0)
    return pd.DataFrame([r + [""] * (width - len(r)) for r in rows], dtype=str)


def _find_header(raw: pd.DataFrame) -> tuple[int, dict[str, int]]:
    for idx in range(min(len(raw), 40)):
        cells = [str(c).strip().lower() for c in raw.iloc[idx].tolist()]
        cols: dict[str, int] = {}
        for key, aliases in _HEADER_ALIASES.items():
            for pos, cell in enumerate(cells):
                if cell in aliases and key not in cols:
                    cols[key] = pos
        if {"date", "particulars", "vch_type", "debit", "credit"} <= set(cols):
            return idx, cols
    raise SourceFormatError("no Day Book header row (Date, Particulars, Vch Type, Debit, Credit)")


def load(
    path: Path,
    client: Client,
    *,
    parties: list[Party] | None = None,
    company_gstin: str | None = None,
    classifier: LedgerClassifier | None = None,
) -> IngestResult:
    """Read a Day Book export for ``client``."""
    raw = _read(Path(path))
    header_idx, cols = _find_header(raw)
    result = IngestResult(source=SOURCE, client_id=client.client_id)
    book = PartyBook(parties or [])
    classifier = classifier or LedgerClassifier()
    groups: list[tuple[int, list[list[Any]]]] = []
    for idx in range(header_idx + 1, len(raw)):
        row = raw.iloc[idx].tolist()
        date_cell = clean_text(row[cols["date"]])
        particulars = clean_text(row[cols["particulars"]])
        if not particulars and not date_cell:
            continue
        if particulars and particulars.lower() in _STOP_WORDS and not date_cell:
            continue
        if not date_cell and not groups:
            continue  # quantity sub-header or stray rows before the first voucher
        if date_cell:
            groups.append((idx, [row]))
        else:
            groups[-1][1].append(row)
    seen: dict[str, int] = {}
    for idx, rows in groups:
        ref = f"row {idx + 1}"
        try:
            voucher = _build(
                rows,
                cols,
                client,
                company_gstin or client.primary_gstin,
                book,
                classifier,
                seen,
                result,
            )
        except (ValueError, AmountParseError, ValidationError) as exc:
            result.quarantine.append(
                QuarantineRow(
                    SOURCE,
                    ref,
                    str(exc).splitlines()[0],
                    {"rows": [list(map(str, r)) for r in rows]},
                )
            )
            continue
        if voucher is not None:
            result.vouchers.append(voucher)
    return result


def _build(  # noqa: PLR0917
    rows: list[list[Any]],
    cols: dict[str, int],
    client: Client,
    gstin: str,
    book: PartyBook,
    classifier: LedgerClassifier,
    seen: dict[str, int],
    result: IngestResult,
) -> Voucher | None:
    first = rows[0]
    posting = parse_date(first[cols["date"]])
    if posting is None:
        raise ValueError("missing date")
    raw_type = clean_text(first[cols["vch_type"]]) or ""
    vtype = map_voucher_type(raw_type)
    if vtype is None:
        result.warnings.append(f"skipped voucher type {raw_type!r}")
        return None
    number = clean_text(first[cols["vch_no"]]) if "vch_no" in cols else None
    entries = []
    for row in rows:
        name = clean_text(row[cols["particulars"]])
        if not name:
            continue
        debit = parse_optional_amount(row[cols["debit"]]) or Decimal(0)
        credit = parse_optional_amount(row[cols["credit"]]) or Decimal(0)
        entries.append(LedgerEntry(name, debit=debit, credit=credit))
    if not entries:
        raise ValueError("voucher has no ledger rows")

    condensed = len(entries) == 1
    head = entries[0].ledger
    party = book.get(head)
    if (
        party is None
        and classifier.classify(head, is_party=False) is LedgerKind.GL
        and vtype
        in {
            VoucherType.PAYMENT,
            VoucherType.RECEIPT,
            VoucherType.SALES_INVOICE,
            VoucherType.PURCHASE_INVOICE,
        }
    ):
        party_name: str | None = (
            head if condensed or vtype in {VoucherType.PAYMENT, VoucherType.RECEIPT} else None
        )
    else:
        party_name = party.name if party else None
    if party is not None:
        for e in entries:
            e.is_party = name_key(e.ledger) == name_key(party.name)

    direction = {
        VoucherType.SALES_INVOICE: Direction.OUTWARD,
        VoucherType.CREDIT_NOTE: Direction.OUTWARD,
        VoucherType.PURCHASE_INVOICE: Direction.INWARD,
        VoucherType.DEBIT_NOTE: Direction.INWARD,
    }.get(vtype, Direction.NONE)
    pos = default_pos(direction, client, party, None)
    if condensed:
        amount = abs(entries[0].net)
        lines: tuple[Any, ...] = ()
        has_detail, rcm, tds_section, tds_amount, mode = False, False, None, None, None
    else:
        folded = fold_entries(
            entries,
            vtype,
            classifier=classifier,
            party_ledger=party.name if party else None,
            foreign_pos=is_foreign(pos),
        )
        result.warnings += [f"{number}: {w}" for w in folded.warnings]
        amount, lines = folded.amount, tuple(folded.lines)
        has_detail, rcm = folded.has_line_detail, folded.is_rcm
        tds_section, tds_amount, mode = folded.tds_section, folded.tds_amount, folded.payment_mode

    number = number or f"{len(seen) + 1}"
    key = f"{vtype}|{financial_year(posting)}|{number}"
    seen[key] = seen.get(key, 0) + 1
    vid = stable_id("TDB", key, seen[key])
    sales = vtype in {VoucherType.SALES_INVOICE, VoucherType.CREDIT_NOTE}
    return Voucher(
        client_id=client.client_id,
        voucher_id=vid,
        source=SourceSystem.TALLY,
        company_gstin=gstin,
        voucher_type=vtype,
        direction=direction,
        voucher_no=number,
        posting_date=posting,
        invoice_no=number if sales else None,
        invoice_date=posting if sales else None,
        party_id=party.party_id if party else None,
        party_name=party_name,
        party_gstin=party.gstin if party else None,
        place_of_supply=pos,
        is_rcm=rcm,
        has_line_detail=has_detail,
        amount=amount,
        payment_mode=mode,
        tds_section=tds_section,
        tds_amount=tds_amount,
        lines=lines,
    )
