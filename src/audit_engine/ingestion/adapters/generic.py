"""Generic flat file (CSV/Excel, one row per invoice or per line) with a user mapping.

The mapping is ``canonical field -> source column``; the UI's manual-mapping screen will
produce it and save it as a profile. Rows sharing a voucher number become one voucher.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path

import pandas as pd
from pydantic import ValidationError

from audit_engine.domain.enums import Direction, SourceSystem, VoucherType
from audit_engine.domain.models import Client, Voucher, VoucherLine
from audit_engine.domain.money import AmountParseError, parse_amount
from audit_engine.domain.states import resolve_state
from audit_engine.ingestion.adapters._common import map_voucher_type, stable_id
from audit_engine.ingestion.base import (
    IngestResult,
    QuarantineRow,
    SourceFormatError,
    clean_text,
    parse_date,
    parse_optional_amount,
    text_records,
)

SOURCE = "generic"
REQUIRED = ("voucher_no", "posting_date", "amount")
_DIRECTIONS = {
    VoucherType.SALES_INVOICE: Direction.OUTWARD,
    VoucherType.CREDIT_NOTE: Direction.OUTWARD,
    VoucherType.PURCHASE_INVOICE: Direction.INWARD,
    VoucherType.DEBIT_NOTE: Direction.INWARD,
}


def load(
    path: Path,
    client: Client,
    mapping: Mapping[str, str],
    *,
    default_type: VoucherType = VoucherType.PURCHASE_INVOICE,
) -> IngestResult:
    """Read a flat file using ``mapping`` (canonical field -> column name)."""
    path = Path(path)
    frame = (
        pd.read_excel(path, dtype=str)
        if path.suffix.lower() in {".xlsx", ".xls"}
        else pd.read_csv(path, dtype=str, keep_default_na=False)
    )
    missing = [f for f in REQUIRED if mapping.get(f) not in frame.columns]
    if missing:
        raise SourceFormatError(f"mapping does not cover required fields {missing}")
    result = IngestResult(source=SOURCE, client_id=client.client_id)
    for number, group in frame.groupby(mapping["voucher_no"], sort=False):
        records = text_records(group)
        try:
            result.vouchers.append(_build(str(number), records, mapping, client, default_type))
        except (ValueError, AmountParseError, ValidationError) as exc:
            result.quarantine.append(
                QuarantineRow(SOURCE, str(number), str(exc).splitlines()[0], records[0])
            )
    return result


def _build(
    number: str,
    records: list[dict[str, str]],
    m: Mapping[str, str],
    client: Client,
    default_type: VoucherType,
) -> Voucher:
    def get(rec: Mapping[str, str], key: str) -> str | None:
        return clean_text(rec.get(m[key])) if key in m else None

    first = records[0]
    vtype = map_voucher_type(get(first, "voucher_type") or "") or default_type
    direction = _DIRECTIONS.get(vtype, Direction.NONE)
    posting = parse_date(get(first, "posting_date"))
    if posting is None:
        raise ValueError("missing posting date")
    lines: list[VoucherLine] = []
    if "taxable_value" in m:
        for i, rec in enumerate(records, start=1):
            lines.append(
                VoucherLine(
                    line_no=i,
                    gl_account=get(rec, "gl_account") or "Unmapped",
                    hsn_sac=get(rec, "hsn_sac"),
                    taxable_value=parse_amount(get(rec, "taxable_value")),
                    gst_rate=parse_optional_amount(get(rec, "gst_rate")) or Decimal(0),
                    cgst=parse_optional_amount(get(rec, "cgst")) or Decimal(0),
                    sgst=parse_optional_amount(get(rec, "sgst")) or Decimal(0),
                    igst=parse_optional_amount(get(rec, "igst")) or Decimal(0),
                )
            )
    return Voucher(
        client_id=client.client_id,
        voucher_id=stable_id("GN", vtype, number, posting),
        source=SourceSystem.GENERIC,
        company_gstin=client.primary_gstin,
        voucher_type=vtype,
        direction=direction,
        voucher_no=number,
        posting_date=posting,
        invoice_no=get(first, "invoice_no") or (number if direction is Direction.OUTWARD else None),
        invoice_date=parse_date(get(first, "invoice_date")),
        party_name=get(first, "party_name"),
        party_gstin=get(first, "party_gstin"),
        place_of_supply=resolve_state(get(first, "place_of_supply")),
        amount=parse_amount(get(first, "amount")),
        created_by=get(first, "created_by"),
        approved_by=get(first, "approved_by"),
        has_line_detail=bool(lines),
        lines=tuple(lines),
    )
