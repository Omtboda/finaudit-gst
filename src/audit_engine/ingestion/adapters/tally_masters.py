"""Tally "List of Ledgers" export with statutory details -> party masters."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from pydantic import ValidationError

from audit_engine.domain.enums import PartyKind
from audit_engine.domain.models import Client, Party
from audit_engine.domain.states import resolve_state
from audit_engine.ingestion.adapters._common import stable_id
from audit_engine.ingestion.base import IngestResult, QuarantineRow, clean_text, text_records

SOURCE = "tally_masters"
_ALIASES = {
    "name": ("name", "ledger name", "particulars"),
    "under": ("under", "group", "parent"),
    "gstin": ("gstin/uin", "gstin", "gst number"),
    "pan": ("pan/it no.", "pan", "income tax number"),
    "state": ("state", "state name"),
    "bank": ("bank a/c no.", "bank account", "account number"),
    "ifsc": ("ifsc code", "ifsc"),
    "phone": ("mobile no.", "phone", "mobile"),
    "address": ("address",),
    "udyam": ("msme reg. no.", "udyam no", "udyam registration number"),
    "msme_type": ("type of enterprise", "msme type"),
}
_PARTY_GROUPS = {"sundry creditors": PartyKind.VENDOR, "sundry debtors": PartyKind.CUSTOMER}


def load(path: Path, client: Client) -> IngestResult:
    """Read party ledgers (Sundry Debtors/Creditors) for ``client``."""
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    lookup = {c.strip().lower(): c for c in frame.columns}
    cols = {k: next((lookup[a] for a in v if a in lookup), None) for k, v in _ALIASES.items()}
    result = IngestResult(source=SOURCE, client_id=client.client_id)
    for i, rec in enumerate(text_records(frame)):

        def get(key: str, rec: dict[str, str] = rec) -> str | None:
            col = cols[key]
            return clean_text(rec[col]) if col else None

        name = get("name")
        kind = _PARTY_GROUPS.get((get("under") or "").lower())
        if not name or kind is None:
            continue
        gstin = get("gstin")
        state = resolve_state(get("state")) or (gstin[:2] if gstin else None) or client.state_code
        udyam = get("udyam")
        try:
            result.parties.append(
                Party(
                    client_id=client.client_id,
                    party_id=stable_id("P", name.lower()),
                    name=name,
                    kind=kind,
                    gstin=gstin,
                    pan=get("pan"),
                    state_code=state,
                    bank_account=get("bank"),
                    ifsc=get("ifsc"),
                    phone=get("phone"),
                    address=get("address"),
                    is_msme=bool(udyam),
                    udyam_no=udyam,
                    msme_category=(get("msme_type") or "").upper() or None,
                )
            )
        except ValidationError as exc:
            result.quarantine.append(
                QuarantineRow(SOURCE, f"row {i + 2}", str(exc).splitlines()[0], rec)
            )
    return result
