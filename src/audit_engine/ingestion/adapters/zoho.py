"""Zoho Books invoice / bill export (one row per line item).

Column names come from the ``zoho_books_invoices`` profile in ``erp_mappings.yaml``.
Sales invoices are recognised by a customer column, bills by a vendor column.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path

import pandas as pd
from pydantic import ValidationError

from audit_engine.config.models import ErpProfile
from audit_engine.domain.enums import Direction, SourceSystem, VoucherType
from audit_engine.domain.models import Client, Voucher, VoucherLine
from audit_engine.domain.money import AmountParseError, parse_amount
from audit_engine.domain.states import resolve_state
from audit_engine.ingestion.adapters._common import is_foreign, stable_id
from audit_engine.ingestion.base import (
    IngestResult,
    QuarantineRow,
    SourceFormatError,
    clean_text,
    parse_date,
    parse_optional_amount,
    text_records,
)

SOURCE = "zoho"


def resolve_columns(columns: list[str], profile: ErpProfile) -> dict[str, str]:
    """Map canonical field -> actual column using the profile's aliases."""
    lookup = {" ".join(c.split()).lower(): c for c in columns}
    out: dict[str, str] = {}
    for field, aliases in profile.columns.items():
        for alias in aliases:
            hit = lookup.get(" ".join(alias.split()).lower())
            if hit:
                out[field] = hit
                break
    return out


def load(
    path: Path, client: Client, profile: ErpProfile, *, company_gstin: str | None = None
) -> IngestResult:
    """Read a Zoho Books export for ``client``."""
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    cols = resolve_columns(list(frame.columns), profile)
    missing = {"invoice_no", "invoice_date", "taxable_value"} - set(cols)
    if missing:
        raise SourceFormatError(f"missing columns for {sorted(missing)}")
    lowered = {c.lower() for c in frame.columns}
    is_bill = "vendor name" in lowered or "bill number" in lowered
    vtype = VoucherType.PURCHASE_INVOICE if is_bill else VoucherType.SALES_INVOICE
    direction = Direction.INWARD if is_bill else Direction.OUTWARD
    result = IngestResult(source=SOURCE, client_id=client.client_id)
    gstin = company_gstin or client.primary_gstin
    for number, group in frame.groupby(cols["invoice_no"], sort=False):
        records = text_records(group)
        try:
            result.vouchers.append(
                _build(str(number), records, cols, profile, client, gstin, vtype, direction)
            )
        except (ValueError, AmountParseError, ValidationError) as exc:
            result.quarantine.append(
                QuarantineRow(SOURCE, str(number), str(exc).splitlines()[0], records[0])
            )
    return result


def _get(rec: Mapping[str, str], cols: dict[str, str], key: str) -> str | None:
    col = cols.get(key)
    return clean_text(rec.get(col)) if col else None


def _build(  # noqa: PLR0917
    number: str,
    records: list[dict[str, str]],
    cols: dict[str, str],
    profile: ErpProfile,
    client: Client,
    gstin: str,
    vtype: VoucherType,
    direction: Direction,
) -> Voucher:
    first = records[0]
    inv_date = parse_date(_get(first, cols, "invoice_date"), (*profile.date_formats, "%d-%b-%Y"))
    if inv_date is None:
        raise ValueError("missing invoice date")
    pos_raw = _get(first, cols, "place_of_supply")
    pos = resolve_state(pos_raw)
    if pos_raw and pos is None:
        raise ValueError(f"unknown place of supply {pos_raw!r}")
    party_gstin = _get(first, cols, "party_gstin")
    if direction is Direction.INWARD:
        pos = pos or client.state_code
    lines = []
    for i, rec in enumerate(records, start=1):
        rate = parse_optional_amount(_get(rec, cols, "gst_rate")) or Decimal(0)
        taxable = parse_amount(_get(rec, cols, "taxable_value"))
        lines.append(
            VoucherLine(
                line_no=i,
                gl_account=_get(rec, cols, "gl_account")
                or ("Purchases" if direction is Direction.INWARD else "Sales"),
                hsn_sac=_get(rec, cols, "hsn_sac"),
                supply_type="EXPORT_WITHOUT_PAYMENT"
                if is_foreign(pos) and rate and not _tax(rec, cols)
                else "TAXABLE",
                taxable_value=taxable,
                gst_rate=rate,
                cgst=parse_optional_amount(_get(rec, cols, "cgst")) or Decimal(0),
                sgst=parse_optional_amount(_get(rec, cols, "sgst")) or Decimal(0),
                igst=parse_optional_amount(_get(rec, cols, "igst")) or Decimal(0),
                cess=parse_optional_amount(_get(rec, cols, "cess")) or Decimal(0),
            )
        )
    total = parse_optional_amount(_get(first, cols, "amount"))
    if total is None:
        total = sum((x.line_total for x in lines), Decimal(0))
    rcm = (_get(first, cols, "is_rcm") or "").lower() in {"true", "yes", "1"}
    return Voucher(
        client_id=client.client_id,
        voucher_id=stable_id("ZO", vtype, number, inv_date),
        source=SourceSystem.ZOHO,
        company_gstin=gstin,
        voucher_type=vtype,
        direction=direction,
        voucher_no=number,
        posting_date=inv_date,
        invoice_no=number,
        invoice_date=inv_date,
        party_name=_get(first, cols, "party_name"),
        party_gstin=party_gstin,
        place_of_supply=pos,
        is_rcm=rcm,
        amount=total,
        irn=clean_text(first.get("IRN")),
        created_by=_get(first, cols, "created_by"),
        lines=tuple(lines),
    )


def _tax(rec: Mapping[str, str], cols: dict[str, str]) -> Decimal:
    return sum(
        (parse_optional_amount(_get(rec, cols, k)) or Decimal(0) for k in ("cgst", "sgst", "igst")),
        Decimal(0),
    )
