"""One client's prepared data, ready for detectors.

``prepare_dataset`` runs Stage 1 and 2: validation with quarantine, party resolution,
netting, settlement matching and recurring-series tagging. Every table carries the
client id and a dataset can only ever hold one client.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from audit_engine.config.models import AppConfig
from audit_engine.domain.frames import LINE_COLUMNS, VOUCHER_COLUMNS, vouchers_to_frames
from audit_engine.domain.models import Client, Employee, Party
from audit_engine.enrich.recurring import tag_recurring
from audit_engine.enrich.settlement import match_settlements
from audit_engine.ingestion.base import IngestResult
from audit_engine.ingestion.netting import apply_netting
from audit_engine.ingestion.normalize import resolve_parties
from audit_engine.ingestion.validate import (
    QUARANTINE_COLUMNS,
    assert_single_client,
    validate_frames,
)

PARTY_COLUMNS = [
    "client_id",
    "party_id",
    "name",
    "kind",
    "gstin",
    "pan",
    "state_code",
    "bank_account",
    "ifsc",
    "phone",
    "address",
    "email",
    "is_msme",
    "msme_category",
    "udyam_no",
]
EMPLOYEE_COLUMNS = [
    "client_id",
    "employee_id",
    "name",
    "department",
    "role",
    "pan",
    "bank_account",
    "phone",
    "address",
    "approval_limit",
]


@dataclass
class AuditDataset:
    """Prepared tables for one client."""

    client: Client
    vouchers: pd.DataFrame
    lines: pd.DataFrame
    parties: pd.DataFrame
    employees: pd.DataFrame
    gstr2b: pd.DataFrame | None = None
    quarantine: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=QUARANTINE_COLUMNS)
    )
    period_end: date | None = None

    def __post_init__(self) -> None:
        """Refuse to hold more than one client's data."""
        assert_single_client(
            self.client.client_id,
            self.vouchers,
            self.lines,
            self.parties,
            self.employees,
            self.gstr2b,
        )
        if self.period_end is None and not self.vouchers.empty:
            self.period_end = pd.Timestamp(self.vouchers["posting_date"].max()).date()


def parties_frame(parties: Iterable[Party]) -> pd.DataFrame:
    """Party models as a table."""
    rows = [p.model_dump(mode="json", exclude={"is_registered"}) for p in parties]
    return pd.DataFrame(rows, columns=PARTY_COLUMNS)


def employees_frame(employees: Iterable[Employee]) -> pd.DataFrame:
    """Employee models as a table."""
    return pd.DataFrame([e.model_dump(mode="json") for e in employees], columns=EMPLOYEE_COLUMNS)


def prepare_dataset(
    config: AppConfig,
    client: Client,
    vouchers: pd.DataFrame,
    lines: pd.DataFrame,
    *,
    parties: pd.DataFrame | None = None,
    employees: pd.DataFrame | None = None,
    gstr2b: pd.DataFrame | None = None,
    quarantine: pd.DataFrame | None = None,
    period_end: date | None = None,
) -> AuditDataset:
    """Validate, resolve parties, net, match settlements and tag recurring series."""
    cid = client.client_id
    parties = parties if parties is not None else pd.DataFrame(columns=PARTY_COLUMNS)
    employees = employees if employees is not None else pd.DataFrame(columns=EMPLOYEE_COLUMNS)
    assert_single_client(cid, vouchers, lines, parties, employees, gstr2b)
    v, ln, q = validate_frames(cid, vouchers, lines)
    v, parties = resolve_parties(cid, v, parties)
    v = apply_netting(v, ln)
    v = match_settlements(v)
    v = tag_recurring(v, ln, config.audit.recurring)
    q_all = (
        pd.concat([x for x in (quarantine, q) if x is not None and not x.empty], ignore_index=True)
        if (quarantine is not None and not quarantine.empty) or not q.empty
        else q
    )
    return AuditDataset(
        client,
        v.reset_index(drop=True),
        ln.reset_index(drop=True),
        parties,
        employees,
        gstr2b,
        q_all,
        period_end,
    )


def dataset_from_ingest(
    config: AppConfig,
    client: Client,
    results: list[IngestResult],
    *,
    gstr2b: pd.DataFrame | None = None,
) -> AuditDataset:
    """Combine adapter outputs for one client and prepare them."""
    merged = IngestResult(source="+".join(r.source for r in results), client_id=client.client_id)
    for r in results:
        merged.extend(r)
    v, ln = vouchers_to_frames(merged.vouchers)
    return prepare_dataset(
        config,
        client,
        v,
        ln,
        parties=parties_frame(merged.parties),
        employees=employees_frame(merged.employees),
        gstr2b=gstr2b,
        quarantine=merged.quarantine_frame(),
    )


def dataset_from_canonical(
    config: AppConfig, client: Client, folder: Path, *, gstr2b: pd.DataFrame | None = None
) -> AuditDataset:
    """Load canonical Parquet tables (e.g. generator output) for one client."""
    folder = Path(folder)
    v = pd.read_parquet(folder / "vouchers.parquet")
    ln = pd.read_parquet(folder / "voucher_lines.parquet")
    for frame, cols in ((v, VOUCHER_COLUMNS), (ln, LINE_COLUMNS)):
        missing = set(cols) - set(frame.columns)
        if missing:
            raise ValueError(f"canonical table missing columns {sorted(missing)}")
    parties = (
        pd.read_parquet(folder / "parties.parquet")
        if (folder / "parties.parquet").exists()
        else None
    )
    employees = (
        pd.read_parquet(folder / "employees.parquet")
        if (folder / "employees.parquet").exists()
        else None
    )
    return prepare_dataset(
        config, client, v, ln, parties=parties, employees=employees, gstr2b=gstr2b
    )
