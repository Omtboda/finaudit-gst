"""Tabular form of the canonical model, used for Parquet and vectorised detectors.

Two tables, joined on ``voucher_id``:

* ``vouchers``: one row per voucher header.
* ``voucher_lines``: one row per rate-wise line.

Money columns end in ``_paise`` and hold ``int64`` paise so dataframe maths stays exact.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import date, time
from decimal import Decimal
from typing import Any, Final

import pandas as pd

from audit_engine.domain.models import Voucher, VoucherLine
from audit_engine.domain.money import from_paise, to_paise

VOUCHER_COLUMNS: Final[dict[str, str]] = {
    "client_id": "string",
    "voucher_id": "string",
    "txn_key": "string",
    "source": "string",
    "company_gstin": "string",
    "voucher_type": "string",
    "direction": "string",
    "voucher_no": "string",
    "fy": "string",
    "posting_date": "datetime64[ns]",
    "posting_time": "string",
    "invoice_no": "string",
    "invoice_date": "datetime64[ns]",
    "party_id": "string",
    "party_name": "string",
    "party_gstin": "string",
    "place_of_supply": "string",
    "is_rcm": "bool",
    "is_reversal": "bool",
    "is_cancelled": "bool",
    "has_line_detail": "bool",
    "amount_paise": "int64",
    "taxable_total_paise": "int64",
    "tax_total_paise": "int64",
    "payment_mode": "string",
    "tds_section": "string",
    "tds_amount_paise": "Int64",
    "irn": "string",
    "altered_at": "datetime64[ns]",
    "bank_account": "string",
    "original_invoice_no": "string",
    "original_invoice_date": "datetime64[ns]",
    "created_by": "string",
    "approved_by": "string",
    "narration": "string",
}

LINE_COLUMNS: Final[dict[str, str]] = {
    "voucher_id": "string",
    "line_no": "int64",
    "gl_account": "string",
    "hsn_sac": "string",
    "description": "string",
    "supply_type": "string",
    "itc_category": "string",
    "gst_rate": "float64",
    "taxable_value_paise": "int64",
    "cgst_paise": "int64",
    "sgst_paise": "int64",
    "igst_paise": "int64",
    "cess_paise": "int64",
}

_LINE_MONEY = ("taxable_value", "cgst", "sgst", "igst", "cess")


def voucher_to_rows(v: Voucher) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Flatten one voucher into a header row and its line rows."""
    header: dict[str, Any] = {
        "client_id": v.client_id,
        "voucher_id": v.voucher_id,
        "txn_key": v.txn_key,
        "source": v.source.value,
        "company_gstin": v.company_gstin,
        "voucher_type": v.voucher_type.value,
        "direction": v.direction.value,
        "voucher_no": v.voucher_no,
        "fy": v.fy,
        "posting_date": v.posting_date,
        "posting_time": v.posting_time.isoformat() if v.posting_time else None,
        "invoice_no": v.invoice_no,
        "invoice_date": v.invoice_date,
        "party_id": v.party_id,
        "party_name": v.party_name,
        "party_gstin": v.party_gstin,
        "place_of_supply": v.place_of_supply,
        "is_rcm": v.is_rcm,
        "is_reversal": v.is_reversal,
        "is_cancelled": v.is_cancelled,
        "has_line_detail": v.has_line_detail,
        "amount_paise": to_paise(v.amount),
        "taxable_total_paise": to_paise(v.taxable_total),
        "tax_total_paise": to_paise(v.tax_total),
        "payment_mode": v.payment_mode.value if v.payment_mode else None,
        "tds_section": v.tds_section,
        "tds_amount_paise": None if v.tds_amount is None else to_paise(v.tds_amount),
        "irn": v.irn,
        "altered_at": v.altered_at,
        "bank_account": v.bank_account,
        "original_invoice_no": v.original_invoice_no,
        "original_invoice_date": v.original_invoice_date,
        "created_by": v.created_by,
        "approved_by": v.approved_by,
        "narration": v.narration,
    }
    lines = []
    for line in v.lines:
        row: dict[str, Any] = {
            "voucher_id": v.voucher_id,
            "line_no": line.line_no,
            "gl_account": line.gl_account,
            "hsn_sac": line.hsn_sac,
            "description": line.description,
            "supply_type": line.supply_type.value,
            "itc_category": line.itc_category.value,
            "gst_rate": float(line.gst_rate),
        }
        for name in _LINE_MONEY:
            row[f"{name}_paise"] = to_paise(getattr(line, name))
        lines.append(row)
    return header, lines


def coerce_frame(rows: Iterable[dict[str, Any]], columns: dict[str, str]) -> pd.DataFrame:
    """Build a dataframe with exactly ``columns`` in order and with their dtypes."""
    frame = pd.DataFrame.from_records(list(rows), columns=list(columns))
    for name, dtype in columns.items():
        if dtype.startswith("datetime"):
            frame[name] = pd.to_datetime(frame[name])
        else:
            frame[name] = frame[name].astype(dtype)  # type: ignore[call-overload]
    return frame


def vouchers_to_frames(vouchers: Iterable[Voucher]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Convert vouchers into the ``(vouchers, voucher_lines)`` table pair."""
    headers: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    for v in vouchers:
        header, rows = voucher_to_rows(v)
        headers.append(header)
        lines.extend(rows)
    return coerce_frame(headers, VOUCHER_COLUMNS), coerce_frame(lines, LINE_COLUMNS)


def _opt(value: Any) -> Any:
    return None if value is None or value is pd.NA or pd.isna(value) else value


def _opt_date(value: Any) -> date | None:
    value = _opt(value)
    return None if value is None else pd.Timestamp(value).date()


def frames_to_vouchers(headers: pd.DataFrame, lines: pd.DataFrame) -> Iterator[Voucher]:
    """Rebuild validated vouchers from the table pair (round-trips :func:`vouchers_to_frames`)."""
    grouped = {key: group for key, group in lines.groupby("voucher_id", sort=False)}
    for rec in headers.to_dict("records"):
        line_models = []
        group = grouped.get(rec["voucher_id"])
        if group is not None:
            for lrec in group.sort_values("line_no").to_dict("records"):
                kwargs = {name: from_paise(int(lrec[f"{name}_paise"])) for name in _LINE_MONEY}
                line_models.append(
                    VoucherLine(
                        line_no=int(lrec["line_no"]),
                        gl_account=lrec["gl_account"],
                        hsn_sac=_opt(lrec["hsn_sac"]),
                        description=_opt(lrec["description"]),
                        supply_type=lrec["supply_type"],
                        itc_category=lrec["itc_category"],
                        gst_rate=Decimal(str(lrec["gst_rate"])),
                        **kwargs,
                    )
                )
        posting_time = _opt(rec["posting_time"])
        tds = _opt(rec["tds_amount_paise"])
        altered = _opt(rec["altered_at"])
        yield Voucher(
            client_id=rec["client_id"],
            voucher_id=rec["voucher_id"],
            source=rec["source"],
            company_gstin=rec["company_gstin"],
            voucher_type=rec["voucher_type"],
            direction=rec["direction"],
            voucher_no=rec["voucher_no"],
            posting_date=_opt_date(rec["posting_date"]),
            posting_time=time.fromisoformat(posting_time) if posting_time else None,
            invoice_no=_opt(rec["invoice_no"]),
            invoice_date=_opt_date(rec["invoice_date"]),
            party_id=_opt(rec["party_id"]),
            party_name=_opt(rec["party_name"]),
            party_gstin=_opt(rec["party_gstin"]),
            place_of_supply=_opt(rec["place_of_supply"]),
            is_rcm=bool(rec["is_rcm"]),
            is_reversal=bool(rec["is_reversal"]),
            is_cancelled=bool(rec["is_cancelled"]),
            has_line_detail=bool(rec["has_line_detail"]),
            amount=from_paise(int(rec["amount_paise"])),
            payment_mode=_opt(rec["payment_mode"]),
            tds_section=_opt(rec["tds_section"]),
            tds_amount=None if tds is None else from_paise(int(tds)),
            irn=_opt(rec["irn"]),
            altered_at=None if altered is None else pd.Timestamp(altered).to_pydatetime(),
            bank_account=_opt(rec["bank_account"]),
            original_invoice_no=_opt(rec["original_invoice_no"]),
            original_invoice_date=_opt_date(rec["original_invoice_date"]),
            created_by=_opt(rec["created_by"]),
            approved_by=_opt(rec["approved_by"]),
            narration=_opt(rec["narration"]),
            lines=tuple(line_models),
        )
