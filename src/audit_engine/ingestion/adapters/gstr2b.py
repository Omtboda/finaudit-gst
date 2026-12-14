"""GSTR-2B JSON (portal download) -> table of supplier-reported invoices.

2B is the counterparty's view, used to reconcile input tax credit. It is kept as its
own table rather than turned into vouchers. A file for another GSTIN is rejected
outright: loading it would mix clients.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import pandas as pd

from audit_engine.domain.gstin import normalize_gstin
from audit_engine.domain.models import Client
from audit_engine.domain.money import to_paise
from audit_engine.ingestion.base import IngestResult, QuarantineRow, parse_date

SOURCE = "gstr2b"
COLUMNS: Final = [
    "client_id",
    "gstin",
    "period",
    "section",
    "ctin",
    "trade_name",
    "inum",
    "inv_date",
    "value_paise",
    "pos",
    "rev",
    "itc_avl",
    "rate",
    "taxable_paise",
    "igst_paise",
    "cgst_paise",
    "sgst_paise",
    "cess_paise",
]


def load(paths: list[Path] | Path, client: Client) -> tuple[pd.DataFrame, IngestResult]:
    """Read one or more GSTR-2B JSON files into a flat item-level table."""
    files = [Path(p) for p in (paths if isinstance(paths, list) else [paths])]
    expanded = [f for p in files for f in (sorted(p.glob("*.json")) if p.is_dir() else [p])]
    result = IngestResult(source=SOURCE, client_id=client.client_id)
    rows: list[dict[str, Any]] = []
    for path in expanded:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            data = doc.get("data", doc)
            gstin = normalize_gstin(str(data.get("gstin", "")))
            period = str(data.get("rtnprd", ""))
        except (ValueError, AttributeError) as exc:
            result.quarantine.append(QuarantineRow(SOURCE, path.name, f"unreadable JSON: {exc}"))
            continue
        if gstin not in client.gstins:
            result.quarantine.append(
                QuarantineRow(
                    SOURCE, path.name, f"GSTIN {gstin} does not belong to client {client.client_id}"
                )
            )
            continue
        for section in ("b2b", "b2ba"):
            for supplier in (data.get("docdata") or {}).get(section, []) or []:
                for inv in supplier.get("inv", []) or []:
                    for item in inv.get("items", []) or []:
                        rows.append(
                            {
                                "client_id": client.client_id,
                                "gstin": gstin,
                                "period": period,
                                "section": section.upper(),
                                "ctin": normalize_gstin(str(supplier.get("ctin", ""))),
                                "trade_name": supplier.get("trdnm"),
                                "inum": str(inv.get("inum", "")).strip(),
                                "inv_date": parse_date(inv.get("dt"), ("%d-%m-%Y",)),
                                "value_paise": to_paise(str(inv.get("val", 0))),
                                "pos": str(inv.get("pos", "")).zfill(2) if inv.get("pos") else None,
                                "rev": inv.get("rev"),
                                "itc_avl": inv.get("itcavl"),
                                "rate": float(item.get("rt", 0)),
                                "taxable_paise": to_paise(str(item.get("txval", 0))),
                                "igst_paise": to_paise(str(item.get("igst", 0))),
                                "cgst_paise": to_paise(str(item.get("cgst", 0))),
                                "sgst_paise": to_paise(str(item.get("sgst", 0))),
                                "cess_paise": to_paise(str(item.get("cess", 0))),
                            }
                        )
    frame = pd.DataFrame(rows, columns=COLUMNS)
    if not frame.empty:
        frame["inv_date"] = pd.to_datetime(frame["inv_date"])
    return frame, result
