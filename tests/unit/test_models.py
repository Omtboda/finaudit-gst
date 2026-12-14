from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from audit_engine.domain.enums import Direction, SourceSystem, VoucherType
from audit_engine.domain.frames import (
    LINE_COLUMNS,
    VOUCHER_COLUMNS,
    frames_to_vouchers,
    vouchers_to_frames,
)
from audit_engine.domain.models import Party, Voucher, VoucherLine


def _line(**kw: Any) -> VoucherLine:
    base: dict[str, Any] = {
        "line_no": 1,
        "gl_account": "Purchase",
        "taxable_value": "₹1,000.00",
        "gst_rate": Decimal(18),
        "cgst": "90",
        "sgst": "90",
    }
    return VoucherLine(**(base | kw))


def _voucher(**kw: Any) -> Voucher:
    base: dict[str, Any] = {
        "client_id": "CLT001",
        "voucher_id": "V1",
        "source": SourceSystem.TALLY,
        "company_gstin": "27aapfu0939f1zv",
        "voucher_type": VoucherType.PURCHASE_INVOICE,
        "direction": Direction.INWARD,
        "voucher_no": "PUR/2526/00001",
        "posting_date": date(2025, 10, 3),
        "invoice_no": "INV-104",
        "invoice_date": date(2025, 10, 1),
        "party_id": "V9",
        "party_gstin": "29AAGCB7383J1Z4",
        "place_of_supply": "27",
        "amount": "1,180.00",
        "lines": (_line(),),
    }
    return Voucher(**(base | kw))


def test_voucher_parses_indian_amounts_and_normalises() -> None:
    v = _voucher()
    assert v.amount == Decimal("1180.00")
    assert v.company_gstin == "27AAPFU0939F1ZV"
    assert v.fy == "2025-26"
    assert v.taxable_total == Decimal("1000.00")
    assert v.tax_total == Decimal("180")


def test_bad_gstin_still_loads() -> None:
    """Invalid GSTINs are a finding for detectors, not a reason to reject the row."""
    assert _voucher(party_gstin="29AAGCB7383J1Z5").party_gstin == "29AAGCB7383J1Z5"


def test_gst_document_needs_lines() -> None:
    with pytest.raises(ValidationError, match="at least one line"):
        _voucher(lines=())


def test_header_only_document_allowed_when_flagged() -> None:
    """A condensed Day Book row has no GST split; it loads as a header-only document."""
    assert _voucher(lines=(), has_line_detail=False).lines == ()


def test_txn_key_separates_clients() -> None:
    assert _voucher(client_id="CLT002").txn_key != _voucher().txn_key


def test_payment_without_lines_is_fine() -> None:
    v = _voucher(voucher_type=VoucherType.PAYMENT, direction=Direction.NONE, lines=())
    assert v.lines == ()


def test_unknown_place_of_supply_rejected() -> None:
    with pytest.raises(ValidationError, match="place-of-supply"):
        _voucher(place_of_supply="55")


def test_pos_zero_padded_and_foreign_allowed() -> None:
    assert _voucher(place_of_supply="7").place_of_supply == "07"
    assert _voucher(place_of_supply="96").place_of_supply == "96"


def test_duplicate_line_numbers_rejected() -> None:
    with pytest.raises(ValidationError, match="duplicate line"):
        _voucher(lines=(_line(), _line()))


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        _voucher(unexpected="x")


def test_txn_key_stable_across_sources_and_formatting() -> None:
    a = _voucher(source=SourceSystem.TALLY, voucher_no="pur/2526/00001")
    b = _voucher(source=SourceSystem.ZOHO, voucher_id="other", posting_date=date(2025, 10, 9))
    assert a.txn_key == b.txn_key
    assert _voucher(voucher_no="PUR/2526/00002").txn_key != a.txn_key


def test_party_registration() -> None:
    p = Party(
        client_id="CLT001",
        party_id="V1",
        name="Mehta Traders",
        kind="VENDOR",
        gstin="29aagcb7383j1z4",
        state_code="29",
    )
    assert p.gstin == "29AAGCB7383J1Z4"
    assert p.is_registered
    assert not Party(
        client_id="CLT001", party_id="V2", name="X", kind="VENDOR", gstin=" ", state_code="29"
    ).is_registered


def test_frames_round_trip() -> None:
    vouchers = [
        _voucher(),
        _voucher(
            voucher_id="V2",
            voucher_type=VoucherType.PAYMENT,
            direction=Direction.NONE,
            lines=(),
            invoice_date=None,
        ),
    ]
    headers, lines = vouchers_to_frames(vouchers)
    assert list(headers.columns) == list(VOUCHER_COLUMNS)
    assert list(lines.columns) == list(LINE_COLUMNS)
    assert headers["amount_paise"].tolist() == [118000, 118000]
    assert list(frames_to_vouchers(headers, lines)) == vouchers
