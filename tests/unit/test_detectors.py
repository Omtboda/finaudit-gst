"""Detectors on small hand-built ledgers: each fires on the bad case, not the good one."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
import pytest

from audit_engine.config import AppConfig
from audit_engine.dataset import AuditDataset, parties_frame, prepare_dataset
from audit_engine.detectors._util import refs_similar
from audit_engine.detectors.compliance.tds import tds_rate
from audit_engine.detectors.recurring.series import usual_days
from audit_engine.detectors.statistical.digits import conformity, leading_digits, mad
from audit_engine.domain.enums import Direction, PaymentMode, SourceSystem, VoucherType
from audit_engine.domain.frames import vouchers_to_frames
from audit_engine.domain.gstin import build_gstin
from audit_engine.domain.models import Client, Party, Voucher, VoucherLine
from audit_engine.pipeline import detect

CLIENT = Client(
    client_id="C1",
    name="Test Co",
    gstins=(build_gstin("27", "AAACT1234Q"),),
    state_code="27",
    aggregate_turnover_inr=Decimal("750000000"),
)
VENDOR_GSTIN = build_gstin("27", "AABCV1234D")
_seq = iter(range(1, 10_000))


def _bill(
    d: date,
    taxable: str,
    *,
    rate: str = "18",
    gl: str = "Consumables",
    igst: bool = False,
    **kw: Any,
) -> Voucher:
    value = Decimal(taxable)
    tax = (value * Decimal(rate) / 100).quantize(Decimal("0.01"))
    half = (tax / 2).quantize(Decimal("0.01"))
    line = VoucherLine(
        line_no=1,
        gl_account=gl,
        taxable_value=value,
        gst_rate=Decimal(rate),
        igst=tax if igst else Decimal(0),
        cgst=Decimal(0) if igst else half,
        sgst=Decimal(0) if igst else tax - half,
    )
    n = next(_seq)
    base: dict[str, Any] = {
        "client_id": "C1",
        "voucher_id": f"B{n}",
        "source": SourceSystem.SYNTHETIC,
        "company_gstin": CLIENT.primary_gstin,
        "voucher_type": VoucherType.PURCHASE_INVOICE,
        "direction": Direction.INWARD,
        "voucher_no": f"PUR/{n:05d}",
        "posting_date": d,
        "invoice_no": f"VEN-{n}",
        "invoice_date": d,
        "party_id": "V1",
        "party_name": "Vendor One",
        "party_gstin": VENDOR_GSTIN,
        "place_of_supply": "27",
        "amount": value + tax,
        "lines": (line,),
    }
    return Voucher(**(base | kw))


def _payment(d: date, amount: str, **kw: Any) -> Voucher:
    n = next(_seq)
    base: dict[str, Any] = {
        "client_id": "C1",
        "voucher_id": f"P{n}",
        "source": SourceSystem.SYNTHETIC,
        "company_gstin": CLIENT.primary_gstin,
        "voucher_type": VoucherType.PAYMENT,
        "direction": Direction.NONE,
        "voucher_no": f"PAY/{n:05d}",
        "posting_date": d,
        "party_id": "V1",
        "party_name": "Vendor One",
        "amount": Decimal(amount),
        "payment_mode": PaymentMode.BANK,
    }
    return Voucher(**(base | kw))


def _data(
    config: AppConfig,
    vouchers: list[Voucher],
    *,
    client: Client = CLIENT,
    parties: list[Party] | None = None,
) -> AuditDataset:
    parties = parties or [
        Party(
            client_id="C1",
            party_id="V1",
            name="Vendor One",
            kind="VENDOR",
            gstin=VENDOR_GSTIN,
            state_code="27",
        )
    ]
    headers, lines = vouchers_to_frames(vouchers)
    return prepare_dataset(
        config,
        client,
        headers,
        lines,
        parties=parties_frame(parties),
        period_end=max(v.posting_date for v in vouchers),
    )


def _flags(config: AppConfig, data: AuditDataset, detector: str) -> pd.DataFrame:
    result = detect(config, data, [detector])
    assert result.runs[0].ran, result.runs[0].reason
    return result.flags_frame()


def test_exact_duplicate_bill(config: AppConfig) -> None:
    first = _bill(date(2025, 6, 2), "40000", invoice_no="VEN-77")
    dup = _bill(date(2025, 6, 9), "40000", invoice_no="VEN-77", invoice_date=date(2025, 6, 2))
    flags = _flags(config, _data(config, [first, dup]), "exact_duplicates")
    assert flags["target_id"].tolist() == [dup.voucher_id]


def test_fuzzy_duplicate_needs_altered_reference(config: AppConfig) -> None:
    a = _bill(date(2025, 6, 2), "40000", invoice_no="VEN-104")
    b = _bill(date(2025, 6, 5), "40000", invoice_no="VEN/104")
    c = _bill(date(2025, 6, 6), "40000", invoice_no="VEN-105")  # next invoice, not a copy
    flags = _flags(config, _data(config, [a, b, c]), "fuzzy_duplicates")
    assert flags["target_id"].tolist() == [b.voucher_id]


def test_cash_limit_is_per_person_per_day(config: AppConfig) -> None:
    day = date(2025, 7, 1)
    split = [_payment(day, "6000", payment_mode=PaymentMode.CASH) for _ in range(2)]
    fine = _payment(date(2025, 7, 2), "9000", payment_mode=PaymentMode.CASH)
    flags = _flags(config, _data(config, [*split, fine]), "cash_payment_limit")
    assert set(flags["target_id"]) == {v.voucher_id for v in split}


def test_backdated_alteration(config: AppConfig) -> None:
    late = _bill(date(2025, 4, 10), "1000", altered_at=datetime(2025, 6, 1, 10, 0))
    quick = _bill(date(2025, 4, 10), "1000", altered_at=datetime(2025, 4, 15, 10, 0))
    flags = _flags(config, _data(config, [late, quick]), "backdated_alteration")
    assert flags["target_id"].tolist() == [late.voucher_id]


def _sale(irn: str | None) -> Voucher:
    customer = build_gstin("29", "AABCC1234F")
    return _bill(
        date(2025, 8, 1),
        "50000",
        voucher_type=VoucherType.SALES_INVOICE,
        direction=Direction.OUTWARD,
        party_gstin=customer,
        place_of_supply="29",
        igst=True,
        irn=irn,
    )


def test_einvoice_depends_on_client_turnover(config: AppConfig) -> None:
    sales = [_sale(None), _sale("a" * 64)]
    flags = _flags(config, _data(config, sales), "einvoice_missing_irn")
    assert flags["target_id"].tolist() == [sales[0].voucher_id]
    small = CLIENT.model_copy(update={"aggregate_turnover_inr": Decimal("30000000")})
    assert _flags(config, _data(config, sales, client=small), "einvoice_missing_irn").empty
    unknown = CLIENT.model_copy(update={"aggregate_turnover_inr": None})
    run = detect(config, _data(config, sales, client=unknown), ["einvoice_missing_irn"]).runs[0]
    assert not run.ran and "turnover" in (run.reason or "")


@pytest.mark.parametrize(
    ("tds", "rule"), [(None, "TDS_NOT_DEDUCTED"), ("3000", "TDS_SHORT_DEDUCTED"), ("6000", None)]
)
def test_tds_on_monthly_rent(config: AppConfig, tds: str | None, rule: str | None) -> None:
    rent = _bill(
        date(2025, 5, 5),
        "60000",
        gl="Office Rent",
        rate="18",
        tds_section="194I_BUILDING" if tds else None,
        tds_amount=Decimal(tds) if tds else None,
    )
    other = _bill(date(2025, 5, 6), "100", gl="Office Rent", tds_amount=Decimal(0))
    flags = _flags(config, _data(config, [rent, other]), "tds_deduction")
    assert flags["rule_code"].tolist() == ([rule] if rule else [])


def test_msme_late_payment_only_for_micro_and_small(config: AppConfig) -> None:
    bill = _bill(date(2025, 4, 1), "10000")
    pay = _payment(date(2025, 6, 10), str(bill.amount), invoice_no=bill.invoice_no)
    for category, expected in (("MICRO", 1), ("MEDIUM", 0)):
        vendor = Party(
            client_id="C1",
            party_id="V1",
            name="Vendor One",
            kind="VENDOR",
            gstin=VENDOR_GSTIN,
            state_code="27",
            is_msme=True,
            msme_category=category,
        )
        flags = _flags(config, _data(config, [bill, pay], parties=[vendor]), "msme_late_payment")
        assert len(flags) == expected


def test_gst_split_and_rate_checks(config: AppConfig) -> None:
    wrong_type = _bill(date(2025, 10, 1), "1000", igst=True)  # intra-state vendor charged IGST
    old_rate = _bill(date(2025, 10, 1), "1000", rate="12")  # 12% abolished from 22-Sep-2025
    good = _bill(date(2025, 10, 1), "1000")
    flags = _flags(config, _data(config, [wrong_type, old_rate, good]), "gst_tax_math")
    got = set(zip(flags["rule_code"], flags["target_id"], strict=True))
    assert got == {
        ("GST_SPLIT_MISMATCH", wrong_type.voucher_id),
        ("GST_RATE_NOT_IN_SLAB", old_rate.voucher_id),
    }


def test_missing_inputs_are_reported_not_skipped(config: AppConfig) -> None:
    result = detect(
        config, _data(config, [_bill(date(2025, 6, 1), "100")]), ["gstr2b_reconciliation"]
    )
    assert result.runs[0].ran is False
    assert result.runs[0].reason == "no gstr2b data supplied"


def test_refs_similar() -> None:
    assert refs_similar("INV-104", "INV/104")
    assert refs_similar("INV-104", "INV-104A")
    assert refs_similar("197", "0197")
    assert not refs_similar("INV-104", "INV-105")


def test_usual_days_handles_month_end_windows() -> None:
    _, q1, q3 = usual_days(np.array([28, 29, 30, 1, 2, 3, 29, 30, 1, 2]))
    assert q3 - q1 <= 4  # the window wraps round the month end instead of spanning it


def test_benford_helpers() -> None:
    rng = np.random.default_rng(1)
    amounts = pd.Series(np.floor(10 ** rng.uniform(2, 6, 5000)).astype("int64"))
    digits = leading_digits(amounts, 1)
    assert conformity(mad(digits, np.arange(1, 10)), (0.006, 0.012, 0.015)) == "close conformity"
    flat = pd.Series(rng.integers(100, 999, 5000))
    assert (
        conformity(mad(leading_digits(flat, 1), np.arange(1, 10)), (0.006, 0.012, 0.015))
        == "nonconformity"
    )


def test_tds_rate_by_pan(config: AppConfig) -> None:
    cfg = config.audit.compliance.tds
    section = next(s for s in cfg.sections if s.code == "194C")
    assert tds_rate(cfg, section, "ABCPE1234F") == Decimal(1)  # individual
    assert tds_rate(cfg, section, "ABCCE1234F") == Decimal(2)  # company
    assert tds_rate(cfg, section, None) == Decimal(20)
