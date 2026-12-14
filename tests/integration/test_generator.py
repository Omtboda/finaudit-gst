"""The generator must produce clean data everywhere except where it says it planted a problem."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from audit_engine.config import AppConfig
from audit_engine.domain.enums import Direction, SupplyType, VoucherType
from audit_engine.domain.gstin import validate_gstin
from audit_engine.ingestion.adapters import tally_daybook
from audit_engine.synthetic import SyntheticLedger, generate_ledger, write_ledger
from audit_engine.synthetic.drafts import EXPECTED_RULES, LabelKind
from audit_engine.synthetic.erp_tally import tally_entries


@pytest.fixture(scope="module")
def ledger(config: AppConfig) -> SyntheticLedger:
    return generate_ledger(config, seed=7, scale=0.3)


def _labelled(ledger: SyntheticLedger, *kinds: str) -> set[str]:
    return {x.voucher_id for x in ledger.labels if x.voucher_id and (not kinds or x.kind in kinds)}


def test_same_seed_same_ledger(config: AppConfig) -> None:
    a = generate_ledger(config, seed=3, scale=0.05)
    b = generate_ledger(config, seed=3, scale=0.05)
    assert a.vouchers == b.vouchers
    assert a.labels == b.labels
    assert generate_ledger(config, seed=4, scale=0.05).vouchers != a.vouchers


def test_every_anomaly_type_is_planted(ledger: SyntheticLedger) -> None:
    kinds = {x.kind for x in ledger.labels if x.label is LabelKind.ANOMALY}
    assert kinds == set(EXPECTED_RULES)


def test_anomaly_rate_is_realistic(ledger: SyntheticLedger) -> None:
    rate = ledger.manifest["anomaly_vouchers"] / ledger.manifest["vouchers"]
    assert 0.015 < rate < 0.045


def test_labels_point_at_real_vouchers(ledger: SyntheticLedger) -> None:
    ids = {v.voucher_id for v in ledger.vouchers}
    assert _labelled(ledger) <= ids
    party_ids = {p.party_id for p in ledger.parties}
    party_labels = [x for x in ledger.labels if x.target.value == "PARTY"]
    assert party_labels and all(x.target_id in party_ids for x in party_labels)


def test_ids_and_voucher_numbers_unique(ledger: SyntheticLedger) -> None:
    assert len({v.voucher_id for v in ledger.vouchers}) == len(ledger.vouchers)
    assert len({v.voucher_no for v in ledger.vouchers}) == len(ledger.vouchers)


def test_tax_math_clean_unless_labelled(ledger: SyntheticLedger, config: AppConfig) -> None:
    planted = _labelled(ledger, "GST_SPLIT_ERROR", "GST_RATE_ERROR", "GST_AMOUNT_ERROR")
    company_state = ledger.company_state
    checked = 0
    for v in ledger.vouchers:
        if v.voucher_type not in {VoucherType.PURCHASE_INVOICE, VoucherType.SALES_INVOICE}:
            continue
        if v.voucher_id in planted:
            continue
        supplier = (v.party_gstin or "")[:2] if v.direction is Direction.INWARD else company_state
        if v.direction is Direction.INWARD and not v.party_gstin:
            continue  # unregistered supplier: state comes from the master, checked elsewhere
        for line in v.lines:
            assert config.gst.is_valid_rate(line.gst_rate, v.invoice_date or v.posting_date), (
                v.voucher_id
            )
            if line.supply_type is not SupplyType.TAXABLE:
                continue
            expected = line.taxable_value * line.gst_rate / 100
            inter = supplier != v.place_of_supply
            if inter:
                assert line.cgst == line.sgst == 0 and abs(line.igst - expected) <= Decimal("0.01")
            else:
                assert line.igst == 0 and line.cgst == line.sgst
                assert abs(line.cgst + line.sgst - expected) <= Decimal("0.02")
            checked += 1
    assert checked > 1000


def test_planted_gst_errors_really_are_wrong(ledger: SyntheticLedger, config: AppConfig) -> None:
    by_id = {v.voucher_id: v for v in ledger.vouchers}
    for vid in _labelled(ledger, "GST_RATE_ERROR"):
        v = by_id[vid]
        assert any(
            not config.gst.is_valid_rate(x.gst_rate, v.invoice_date or v.posting_date)
            for x in v.lines
        )


def test_gstins_valid_unless_labelled(ledger: SyntheticLedger) -> None:
    bad_parties = {
        x.target_id
        for x in ledger.labels
        if x.kind == "INVALID_GSTIN" and x.target.value == "PARTY"
    }
    for party in ledger.parties:
        if party.gstin:
            assert validate_gstin(party.gstin).is_valid is (party.party_id not in bad_parties)


def test_sod_only_where_planted(ledger: SyntheticLedger) -> None:
    sod = {v.voucher_id for v in ledger.vouchers if v.created_by and v.created_by == v.approved_by}
    assert sod == _labelled(ledger, "SOD_VIOLATION")


def test_threshold_clusters_sit_just_below_a_limit(
    ledger: SyntheticLedger, config: AppConfig
) -> None:
    by_id = {v.voucher_id: v for v in ledger.vouchers}
    limits = config.audit.limit_values
    for vid in _labelled(ledger, "THRESHOLD_SPLIT"):
        amount = by_id[vid].amount
        assert any(limit * Decimal("0.95") <= amount < limit for limit in limits), amount


def test_exact_duplicates_match_original(ledger: SyntheticLedger) -> None:
    by_id = {v.voucher_id: v for v in ledger.vouchers}
    for label in (x for x in ledger.labels if x.kind == "EXACT_DUPLICATE"):
        dup, orig = by_id[label.voucher_id or ""], by_id[label.related_ids[0]]
        assert (dup.party_id, dup.invoice_no, dup.invoice_date, dup.amount) == (
            orig.party_id,
            orig.invoice_no,
            orig.invoice_date,
            orig.amount,
        )
        assert dup.posting_date >= orig.posting_date


def test_straddles_gst_2(ledger: SyntheticLedger) -> None:
    rates = Counter(
        (v.posting_date.isoformat() >= "2025-09-22", line.gst_rate)
        for v in ledger.vouchers
        for line in v.lines
    )
    assert rates[(False, Decimal(12))] > 0
    assert rates[(True, Decimal(12))] <= len(_labelled(ledger, "GST_RATE_ERROR"))


def test_legit_edge_cases_present(ledger: SyntheticLedger) -> None:
    kinds = {x.kind for x in ledger.labels if x.label is LabelKind.LEGIT_EDGE}
    assert {
        "ADVANCE_PLUS_BALANCE",
        "LEGIT_REVERSAL",
        "LEGIT_CREDIT_NOTE",
        "LEGIT_CONTRA",
        "LEGIT_WEEKEND",
        "YEAR_END_BULK",
        "RENT_ESCALATION",
        "FIXED_PRICE_REPEAT",
    } <= kinds


def test_reversals_net_to_zero(ledger: SyntheticLedger) -> None:
    by_id = {v.voucher_id: v for v in ledger.vouchers}
    for label in (x for x in ledger.labels if x.kind == "LEGIT_REVERSAL"):
        assert by_id[label.voucher_id or ""].amount + by_id[label.related_ids[0]].amount == 0


def test_tally_vouchers_balance(ledger: SyntheticLedger) -> None:
    for v in ledger.vouchers:
        entries = tally_entries(v)
        assert sum(dr for _, dr, _ in entries) == sum(cr for _, _, cr in entries), v.voucher_id


def test_writers(ledger: SyntheticLedger, tmp_path: Path) -> None:
    paths = write_ledger(ledger, tmp_path, seed=7)
    headers = pd.read_parquet(paths["vouchers"])
    assert len(headers) == len(ledger.vouchers)
    assert "label" not in headers.columns and "kind" not in headers.columns  # no leakage
    labels = pd.read_csv(tmp_path / "ground_truth" / "labels.csv")
    assert set(labels["label"]) == {"ANOMALY", "LEGIT_EDGE"}

    daybook = tally_daybook.load(paths["tally"], ledger.client)
    assert not daybook.quarantine
    assert len(daybook.vouchers) == len(ledger.vouchers)
    assert (tmp_path / "client.json").exists()

    zoho = pd.read_csv(paths["zoho"], dtype=str)
    assert len(zoho) == sum(
        len(v.lines) for v in ledger.vouchers if v.voucher_type is VoucherType.SALES_INVOICE
    )

    files = sorted(paths["gstr2b"].glob("*.json"))
    assert files
    doc = json.loads(files[0].read_text())
    inv = doc["data"]["docdata"]["b2b"][0]["inv"][0]
    assert {"inum", "dt", "val", "pos", "rev", "items"} <= set(inv)

    in_2b: dict[str, set[str]] = defaultdict(set)
    for f in files:
        for sup in json.loads(f.read_text())["data"]["docdata"]["b2b"]:
            for i in sup["inv"]:
                in_2b[sup["ctin"]].add(i["inum"])
    by_id = {v.voucher_id: v for v in ledger.vouchers}
    for vid in _labelled(ledger, "MISSING_IN_2B"):
        v = by_id[vid]
        assert v.invoice_no not in in_2b[v.party_gstin or ""]
    assert json.loads((tmp_path / "manifest.json").read_text())["seed"] == 7
