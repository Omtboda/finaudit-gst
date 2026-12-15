"""End-to-end run for one client folder: load, prepare, detect, write results.

Folder layout (what ``audit-engine generate`` writes, and what a CA firm's import
step should produce per client)::

    <client folder>/
        client.json             client profile (id, GSTINs, state, turnover)
        canonical/*.parquet     or
        erp/tally_vouchers.xml  + erp/tally_ledger_masters.csv, erp/employee_master.csv
        erp/gstr2b/*.json       optional, enables the 2B reconciliation
        ground_truth/labels.parquet  synthetic data only: enables the recall check
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from audit_engine.benchmark.recall import recall_by_kind
from audit_engine.config.models import AppConfig
from audit_engine.dataset import AuditDataset, dataset_from_canonical, dataset_from_ingest
from audit_engine.detectors.runner import DetectionResult
from audit_engine.domain.models import Client, Employee
from audit_engine.ingestion.adapters import gstr2b, tally_masters, tally_xml
from audit_engine.ingestion.base import IngestResult
from audit_engine.pipeline import detect

SOURCES = ("canonical", "tally")


@dataclass
class AuditRun:
    """Outputs of one client run."""

    client: Client
    data: AuditDataset
    result: DetectionResult
    written: dict[str, Path] = field(default_factory=dict)
    recall: pd.DataFrame | None = None

    def summary_lines(self) -> list[str]:
        """Short text summary for the command line."""
        flags = self.result.flags_frame()
        runs = self.result.runs_frame()
        vouchers = flags.loc[flags["target"] == "VOUCHER", "target_id"].nunique()
        lines = [
            f"{self.client.client_id} {self.client.name}: {len(self.data.vouchers):,} vouchers, "
            f"{len(self.data.quarantine):,} quarantined",
            f"{len(flags):,} flags on {vouchers:,} vouchers from {int(runs['ran'].sum())} "
            "detectors",
        ]
        skipped = runs[~runs["ran"]]
        lines += [f"  not run: {r.detector} ({r.reason})" for r in skipped.itertuples()]
        for code, n in flags["rule_code"].value_counts().items():
            lines.append(f"  {code:<30} {n:>6,}")
        if self.recall is not None and not self.recall.empty:
            total = self.recall[["labelled", "caught"]].sum()
            lines.append(
                f"Recall on synthetic labels: {total['caught']:,} of {total['labelled']:,} "
                f"({total['caught'] / total['labelled']:.1%})"
            )
        lines += [f"Wrote {p}" for p in self.written.values()]
        return lines


def load_client(folder: Path) -> Client:
    """Client profile from ``client.json``."""
    path = Path(folder) / "client.json"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: every client folder needs a client profile")
    return Client.model_validate_json(path.read_text(encoding="utf-8"))


def _employees(path: Path, client: Client) -> list[Employee]:
    if not path.exists():
        return []
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    records = [{k: (v or None) for k, v in rec.items()} for rec in frame.to_dict("records")]
    return [
        Employee.model_validate({**r, "client_id": client.client_id})
        for r in records
        if r.get("client_id") in (None, client.client_id)
    ]


def load_dataset(config: AppConfig, folder: Path, client: Client, source: str) -> AuditDataset:
    """Prepared dataset for one client from the chosen source."""
    folder = Path(folder)
    b2b_files = sorted((folder / "erp" / "gstr2b").glob("*.json"))
    b2b = gstr2b.load(b2b_files, client)[0] if b2b_files else None
    if source == "canonical":
        return dataset_from_canonical(config, client, folder / "canonical", gstr2b=b2b)
    if source == "tally":
        erp = folder / "erp"
        master_file = erp / "tally_ledger_masters.csv"
        masters = (
            tally_masters.load(master_file, client)
            if master_file.exists()
            else IngestResult("tally_masters", client.client_id)
        )
        vouchers = tally_xml.load(erp / "tally_vouchers.xml", client, parties=masters.parties)
        staff = IngestResult("employees", client.client_id)
        staff.employees = _employees(erp / "employee_master.csv", client)
        return dataset_from_ingest(config, client, [masters, vouchers, staff], gstr2b=b2b)
    raise ValueError(f"unknown source {source!r}; expected one of {SOURCES}")


def audit_folder(
    config: AppConfig, folder: Path, *, source: str = "canonical", out: Path | None = None
) -> AuditRun:
    """Load, prepare and detect for one client folder, writing flags and the run log."""
    folder = Path(folder)
    client = load_client(folder)
    data = load_dataset(config, folder, client, source)
    result = detect(config, data)
    run = AuditRun(client, data, result)
    out = Path(out) if out else folder / "audit"
    out.mkdir(parents=True, exist_ok=True)
    flags = result.flags_frame()
    flags.assign(
        evidence=flags["evidence"].map(str), related_ids=flags["related_ids"].map(" ".join)
    ).to_csv(out / "flags.csv", index=False)
    result.runs_frame().to_csv(out / "detector_runs.csv", index=False)
    data.quarantine.to_csv(out / "quarantine.csv", index=False)
    run.written = {
        "flags": out / "flags.csv",
        "runs": out / "detector_runs.csv",
        "quarantine": out / "quarantine.csv",
    }
    labels = folder / "ground_truth" / "labels.parquet"
    if labels.exists() and source == "canonical":
        run.recall = recall_by_kind(pd.read_parquet(labels), flags, data.vouchers)
        run.recall.to_csv(out / "recall_by_kind.csv", index=False)
        run.written["recall"] = out / "recall_by_kind.csv"
    return run
