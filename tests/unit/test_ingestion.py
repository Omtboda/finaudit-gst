"""Party resolution, netting, ledger folding and the tenancy guard."""

from datetime import date
from decimal import Decimal
from typing import Any

import pandas as pd
import pytest

from audit_engine.domain.enums import Direction, SourceSystem, VoucherType
from audit_engine.domain.frames import vouchers_to_frames
from audit_engine.domain.gstin import build_gstin
from audit_engine.domain.models import Voucher, VoucherLine
from audit_engine.ingestion.ledger_fold import LedgerEntry, LedgerKind, _gst_lines
from audit_engine.ingestion.netting import apply_netting
from audit_engine.ingestion.normalize import normalize_name, resolve_parties
from audit_engine.ingestion.validate import TenantMismatchError, assert_single_client


def _parties(*rows: dict[str, Any]) -> pd.DataFrame:
    base = {
        "client_id": "C1",
        "kind": "VENDOR",
        "gstin": None,
        "pan": None,
        "state_code": "27",
        "bank_account": None,
    }
    return pd.DataFrame([base | r for r in rows])


def _clusters(parties: pd.DataFrame) -> dict[str, str]:
    vouchers = pd.DataFrame(
        {
            "party_id": pd.array([], dtype="string"),
            "party_name": pd.array([], dtype="string"),
            "party_gstin": pd.array([], dtype="string"),
        }
    )
    _, out = resolve_parties("C1", vouchers, parties)
    return dict(zip(out["party_id"], out["party_cluster_id"], strict=True))


def test_normalize_name_drops_legal_suffixes() -> None:
    assert normalize_name("M/s Mehta Traders Pvt. Ltd.") == "mehta traders"
    assert normalize_name("Comar Enterprises") != normalize_name("Comar LLP")


def test_same_pan_merges_across_states() -> None:
    c = _clusters(
        _parties(
            {
                "party_id": "A",
                "name": "Mehta Traders",
                "gstin": build_gstin("27", "AAGCM1234B"),
                "state_code": "27",
            },
            {"party_id": "B", "name": "Mehta Trading Co", "pan": "AAGCM1234B", "state_code": "29"},
        )
    )
    assert c["A"] == c["B"]


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (
            {"name": "Mehta Traders", "pan": "AAGCM1234B"},
            {"name": "Mehta Traders", "pan": "AAGCM9999B"},
        ),
        (
            {"name": "Mehta Traders", "state_code": "27"},
            {"name": "Mehta Traders", "state_code": "33"},
        ),
        (
            {"name": "Mehta Traders", "kind": "VENDOR"},
            {"name": "Mehta Traders", "kind": "CUSTOMER"},
        ),
        ({"name": "Mehta Traders 1"}, {"name": "Mehta Traders 2"}),
        (
            {"name": "Mehta Traders", "bank_account": "111"},
            {"name": "Rao Steel", "bank_account": "111"},
        ),
    ],
)
def test_name_merges_refused(a: dict[str, Any], b: dict[str, Any]) -> None:
    c = _clusters(_parties({"party_id": "A"} | a, {"party_id": "B"} | b))
    assert c["A"] != c["B"]


def test_fuzzy_name_merges_when_compatible() -> None:
    c = _clusters(
        _parties(
            {"party_id": "A", "name": "Mehta Traders Pvt Ltd"},
            {"party_id": "B", "name": "M/s Mehta Traders"},
        )
    )
    assert c["A"] == c["B"]


def _line(no: int, gl: str, value: str) -> VoucherLine:
    return VoucherLine(line_no=no, gl_account=gl, taxable_value=Decimal(value), gst_rate=Decimal(0))


def _v(vid: str, vtype: VoucherType, d: date, amount: str, **kw: Any) -> Voucher:
    gst_doc = vtype in {VoucherType.SALES_INVOICE, VoucherType.PURCHASE_INVOICE}
    lines: tuple[VoucherLine, ...]
    if vtype is VoucherType.JOURNAL:  # two signed legs
        lines = (_line(1, "Rent", amount), _line(2, "Expenses Payable", str(-Decimal(amount))))
    else:
        lines = (_line(1, "Rent", amount),) if gst_doc else ()
    base: dict[str, Any] = {
        "client_id": "C1",
        "voucher_id": vid,
        "source": SourceSystem.SYNTHETIC,
        "company_gstin": "27AAACF1234M1ZQ",
        "voucher_type": vtype,
        "direction": Direction.INWARD if gst_doc else Direction.NONE,
        "voucher_no": vid,
        "posting_date": d,
        "amount": abs(Decimal(amount)),
        "lines": lines,
    }
    return Voucher(**(base | kw))


def test_netting_pairs_reversals_and_skips_genuine_entries() -> None:
    entries = [
        _v("J1", VoucherType.JOURNAL, date(2025, 5, 1), "5000"),
        _v("J2", VoucherType.JOURNAL, date(2025, 5, 20), "-5000", is_reversal=True),
        _v("J3", VoucherType.JOURNAL, date(2025, 9, 1), "-5000"),  # outside the window
        _v("C1V", VoucherType.CONTRA, date(2025, 5, 2), "10000"),
        _v("P1", VoucherType.PURCHASE_INVOICE, date(2025, 5, 3), "800", is_cancelled=True),
        _v("P2", VoucherType.PURCHASE_INVOICE, date(2025, 5, 4), "900"),
    ]
    headers, lines = vouchers_to_frames(entries)
    headers["party_cluster_id"] = pd.NA
    out = apply_netting(headers, lines).set_index("voucher_id")
    assert out.loc["J1", "netting_group"] == out.loc["J2", "netting_group"] == "REV-J1"
    assert out.loc["C1V", "netting_reason"] == "CONTRA"
    assert out.loc["P1", "netting_reason"] == "CANCELLED"
    assert not out.loc["P2", "is_netted"]
    assert not out.loc["J3", "is_netted"]


def test_fold_splits_one_ledger_across_two_rates() -> None:
    """A condensed export can put two rates on one expense ledger."""
    gl = [LedgerEntry("Consumables", debit=Decimal("1505.55"))]
    taxes = [
        (LedgerEntry("Input IGST @ 5%", debit=Decimal("5.27")), LedgerKind.IGST),
        (LedgerEntry("Input IGST @ 18%", debit=Decimal("252.03")), LedgerKind.IGST),
    ]
    lines = _gst_lines(gl, taxes, foreign_pos=False, warnings=[])
    assert [ln.line_no for ln in lines] == [1, 2]
    assert {ln.gst_rate for ln in lines} == {Decimal(5), Decimal(18)}


def test_fold_doubles_cgst_rate() -> None:
    gl = [LedgerEntry("Freight", debit=Decimal("1000"))]
    taxes = [
        (LedgerEntry("Input CGST @ 9%", debit=Decimal("90")), LedgerKind.CGST),
        (LedgerEntry("Input SGST @ 9%", debit=Decimal("90")), LedgerKind.SGST),
    ]
    (line,) = _gst_lines(gl, taxes, foreign_pos=False, warnings=[])
    assert line.gst_rate == Decimal(18)
    assert line.cgst == line.sgst == Decimal(90)


def test_tenancy_guard() -> None:
    mixed = pd.DataFrame({"client_id": ["C1", "C2"]})
    with pytest.raises(TenantMismatchError, match="C2"):
        assert_single_client("C1", mixed)
    assert_single_client("C1", pd.DataFrame({"client_id": ["C1"]}), None)
