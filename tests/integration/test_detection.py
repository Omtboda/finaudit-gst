"""End to end on a synthetic client: detectors against the generator's labels.

Thresholds are deliberately below what the current build achieves (95-100% per kind on
the full-size data) so normal random variation does not fail the suite, while a broken
detector does.
"""

from pathlib import Path

import pandas as pd
import pytest

from audit_engine.benchmark.recall import legit_false_positives, recall_by_kind
from audit_engine.config import AppConfig
from audit_engine.ingestion.adapters import gstr2b
from audit_engine.ingestion.validate import TenantMismatchError
from audit_engine.synthetic import write_ledger
from audit_engine.synthetic.portfolio import DEMO_CLIENTS, generate_portfolio
from audit_engine.workflow import AuditRun, audit_folder, load_dataset

PHASE_3_KINDS = {"GHOST_VENDOR", "APPROVAL_COLLUSION"}  # graph detectors come in Phase 3
# Legit edge cases that must never be flagged. Weekend/holiday and year-end postings are
# expected to get a low-weight timing flag; scoring decides whether that is an alert.
NEVER_FLAG = {
    "LEGIT_CONTRA",
    "LEGIT_REVERSAL",
    "LEGIT_CREDIT_NOTE",
    "ADVANCE_PLUS_BALANCE",
    "FIXED_PRICE_REPEAT",
}


@pytest.fixture(scope="module")
def portfolio(config: AppConfig, tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("portfolio")
    for ledger in generate_portfolio(config, 2, seed=11, scale=0.2):
        write_ledger(ledger, root / ledger.client.client_id, seed=11)
    return root


@pytest.fixture(scope="module")
def run(config: AppConfig, portfolio: Path) -> AuditRun:
    return audit_folder(config, portfolio / "CLT001")


def test_every_detector_ran(run: AuditRun) -> None:
    runs = run.result.runs_frame()
    assert runs["ran"].all(), runs.loc[~runs["ran"], ["detector", "reason"]].to_string()


def test_recall_per_anomaly_kind(run: AuditRun, portfolio: Path) -> None:
    labels = pd.read_parquet(portfolio / "CLT001" / "ground_truth" / "labels.parquet")
    recall = recall_by_kind(labels, run.result.flags_frame(), run.data.vouchers)
    recall = recall[~recall["kind"].isin(PHASE_3_KINDS)]
    weak = recall[recall["recall"] < 0.8]
    assert weak.empty, weak.to_string()
    assert recall["caught"].sum() / recall["labelled"].sum() >= 0.95


def test_legit_edge_cases_not_flagged(run: AuditRun, portfolio: Path) -> None:
    labels = pd.read_parquet(portfolio / "CLT001" / "ground_truth" / "labels.parquet")
    labels = labels[
        ~labels["voucher_id"].isin(labels.loc[labels["label"] == "ANOMALY", "voucher_id"])
    ]
    fp = legit_false_positives(labels, run.result.flags_frame()).set_index("kind")
    flagged = fp.loc[fp.index.intersection(list(NEVER_FLAG)), "flagged"]
    assert (flagged == 0).all(), fp.to_string()


def test_tally_import_matches_canonical(config: AppConfig, portfolio: Path, run: AuditRun) -> None:
    tally = audit_folder(config, portfolio / "CLT001", source="tally", out=portfolio / "tally_out")
    assert tally.data.quarantine.empty
    a = run.result.flags_frame()["rule_code"].value_counts().to_dict()
    b = tally.result.flags_frame()["rule_code"].value_counts().to_dict()
    # Tally does not say which purchases are blocked credits (s.17(5)), so until the
    # Phase 4 classifier tags them the ITC checks see a few more bills there.
    itc = {"ITC_180_DAY_UNPAID", "ITC_2B_VALUE_MISMATCH", "ITC_NOT_IN_2B"}
    assert {k: v for k, v in a.items() if k not in itc} == {
        k: v for k, v in b.items() if k not in itc
    }
    assert all(b.get(k, 0) >= a.get(k, 0) for k in itc)


def test_clients_never_mix(config: AppConfig, portfolio: Path) -> None:
    other = DEMO_CLIENTS[1]
    files = sorted((portfolio / "CLT001" / "erp" / "gstr2b").glob("*.json"))
    frame, result = gstr2b.load(files, other)  # CLT001's returns offered to CLT002
    assert frame.empty and len(result.quarantine) == len(files)
    data = load_dataset(config, portfolio / "CLT002", other, "canonical")
    with pytest.raises(TenantMismatchError):
        type(data)(
            data.client,
            pd.concat([data.vouchers, data.vouchers.assign(client_id="CLT001")]),
            data.lines,
            data.parties,
            data.employees,
        )
