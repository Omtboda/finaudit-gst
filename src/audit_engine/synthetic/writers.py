"""Write a synthetic ledger to disk.

Layout::

    <out>/
      canonical/   vouchers.parquet, voucher_lines.parquet, parties.parquet, employees.parquet
      erp/         tally_vouchers.xml, tally_daybook.csv, tally_ledger_masters.csv,
                   employee_master.csv, zoho_sales_invoices.csv, gstr2b/<MMYYYY>.json
      ground_truth/labels.parquet, labels.csv   <- never fed to the engine
      manifest.json

The ``erp/`` files deliberately look like real exports (Tally double-entry rows, Zoho
name variants, Indian number formatting) so Phase 2 adapters are tested on messy input.
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from audit_engine.domain.enums import VoucherType
from audit_engine.domain.frames import vouchers_to_frames
from audit_engine.domain.fy import return_period
from audit_engine.domain.models import Voucher
from audit_engine.domain.money import format_inr
from audit_engine.domain.states import STATE_ALPHA, state_name
from audit_engine.synthetic.drafts import Draft, LineSpec, compute_lines
from audit_engine.synthetic.erp_tally import (
    write_ledger_masters,
    write_tally_daybook,
    write_tally_xml,
)
from audit_engine.synthetic.generator import SyntheticLedger


def write_ledger(ledger: SyntheticLedger, out_dir: Path, *, seed: int = 0) -> dict[str, Path]:
    """Write all outputs and return the main paths."""
    out_dir = Path(out_dir)
    paths: dict[str, Path] = {}
    canonical = out_dir / "canonical"
    canonical.mkdir(parents=True, exist_ok=True)
    headers, lines = vouchers_to_frames(ledger.vouchers)
    paths["vouchers"] = _parquet(headers, canonical / "vouchers.parquet")
    paths["voucher_lines"] = _parquet(lines, canonical / "voucher_lines.parquet")
    parties = pd.DataFrame([p.model_dump(mode="json") for p in ledger.parties])
    paths["parties"] = _parquet(parties, canonical / "parties.parquet")
    employees = pd.DataFrame([e.model_dump(mode="json") for e in ledger.employees])
    paths["employees"] = _parquet(employees, canonical / "employees.parquet")

    truth = out_dir / "ground_truth"
    truth.mkdir(parents=True, exist_ok=True)
    labels = labels_frame(ledger)
    paths["labels"] = _parquet(labels, truth / "labels.parquet")
    labels.to_csv(truth / "labels.csv", index=False)

    erp = out_dir / "erp"
    erp.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    name = ledger.client.name
    paths["tally_xml"] = write_tally_xml(ledger.vouchers, erp / "tally_vouchers.xml", name)
    paths["tally"] = write_tally_daybook(
        ledger.vouchers, erp / "tally_daybook.csv", rng, name, "Plot 12, MIDC, India"
    )
    paths["tally_masters"] = write_ledger_masters(ledger.parties, erp / "tally_ledger_masters.csv")
    employees = pd.DataFrame([e.model_dump(mode="json") for e in ledger.employees])
    employees.to_csv(erp / "employee_master.csv", index=False)
    paths["zoho"] = write_zoho_sales(ledger.vouchers, erp / "zoho_sales_invoices.csv", rng)
    paths["gstr2b"] = write_gstr2b(ledger, erp / "gstr2b")

    paths["client"] = out_dir / "client.json"
    paths["client"].write_text(ledger.client.model_dump_json(indent=2), encoding="utf-8")
    paths["manifest"] = out_dir / "manifest.json"
    paths["manifest"].write_text(json.dumps(ledger.manifest, indent=2), encoding="utf-8")
    return paths


def _parquet(frame: pd.DataFrame, path: Path) -> Path:
    frame.to_parquet(path, index=False)
    return path


def labels_frame(ledger: SyntheticLedger) -> pd.DataFrame:
    """Ground-truth labels as a table."""
    rows = [
        {
            "label": x.label.value,
            "kind": x.kind,
            "target": x.target.value,
            "target_id": x.target_id,
            "voucher_id": x.voucher_id,
            "expected_rules": ",".join(x.expected_rules),
            "related_ids": ",".join(x.related_ids),
            "note": x.note,
        }
        for x in ledger.labels
    ]
    return pd.DataFrame(
        rows,
        columns=[
            "label",
            "kind",
            "target",
            "target_id",
            "voucher_id",
            "expected_rules",
            "related_ids",
            "note",
        ],
    )


# ---------------------------------------------------------------------- Zoho


_ALPHA = {code: alpha for alpha, code in reversed(list(STATE_ALPHA.items()))}


def _name_variant(name: str, rng: random.Random) -> str:
    roll = rng.random()
    if roll < 0.70:
        return name
    swaps = [
        ("Pvt Ltd", "Pvt. Ltd."),
        ("Pvt Ltd", "Private Limited"),
        ("Private Limited", "Pvt Ltd"),
        ("& Co", "and Co"),
        ("Traders", "Trader"),
    ]
    for old, new in rng.sample(swaps, len(swaps)):
        if old in name:
            return name.replace(old, new)
    if roll < 0.85:
        return name.upper()
    return f"{name}  "


def write_zoho_sales(vouchers: list[Voucher], path: Path, rng: random.Random) -> Path:
    """Zoho Books invoice export: one row per line item, with typical inconsistencies."""
    rows: list[dict[str, Any]] = []
    for v in vouchers:
        if v.voucher_type is not VoucherType.SALES_INVOICE:
            continue
        name = _name_variant(v.party_name or "", rng)
        gstin = v.party_gstin or ""
        if gstin and rng.random() < 0.1:
            gstin = gstin.lower()
        date_fmt = "%d/%m/%Y" if rng.random() < 0.9 else "%Y-%m-%d"
        for line in v.lines:
            rows.append(
                {
                    "Invoice Number": v.invoice_no,
                    "Invoice Date": (v.invoice_date or v.posting_date).strftime(date_fmt),
                    "Customer Name": name,
                    "GST Identification Number (GSTIN)": gstin,
                    "Place of Supply": _ALPHA.get(v.place_of_supply or "", "")
                    if rng.random() < 0.8
                    else state_name(v.place_of_supply or ""),
                    "HSN/SAC": line.hsn_sac,
                    "Item Total": f"{line.taxable_value:.2f}",
                    "Item Tax %": f"{line.gst_rate.normalize()}",
                    "CGST": f"{line.cgst:.2f}",
                    "SGST": f"{line.sgst:.2f}",
                    "IGST": f"{line.igst:.2f}",
                    "Total": format_inr(v.amount) if rng.random() < 0.3 else f"{v.amount:.2f}",
                    "Account": line.gl_account,
                    "Created By": v.created_by,
                    "IRN": v.irn or "",
                }
            )
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


# ---------------------------------------------------------------------- GSTR-2B


def _f(value: Decimal) -> float:
    return float(round(value, 2))


def write_gstr2b(ledger: SyntheticLedger, folder: Path) -> Path:
    """Monthly GSTR-2B B2B JSON in portal shape, from registered vendors' bills.

    Values are what a correct supplier would have filed, so booking errors show up as
    mismatches. Bills in ``gstr2b_excluded`` are left out (supplier did not file).
    Credit/debit notes (``cdnr``) are not generated yet.
    """
    folder.mkdir(parents=True, exist_ok=True)
    by_period: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    seen: set[tuple[str, str]] = set()
    for v in ledger.vouchers:
        if v.voucher_type is not VoucherType.PURCHASE_INVOICE or not v.party_gstin:
            continue
        if v.voucher_id in ledger.gstr2b_excluded:
            continue
        ctin = ledger.true_gstins.get(v.party_id or "", v.party_gstin)
        key = (ctin, (v.invoice_no or "").upper())
        if key in seen:
            continue  # a duplicate booking is still one supplier invoice
        seen.add(key)
        inv_date = v.invoice_date or v.posting_date
        specs = []
        for line in v.lines:
            rate = (
                line.gst_rate
                if line.gst_rate in {Decimal(r) for r in (0, 5, 12, 18, 28, 40)}
                else Decimal(18)
            )
            specs.append(
                LineSpec(
                    line.gl_account,
                    line.hsn_sac,
                    None,
                    line.supply_type,
                    line.itc_category,
                    int(line.taxable_value * 100),
                    rate,
                )
            )
        filed = compute_lines(
            Draft(
                v.voucher_id,
                v.voucher_type,
                v.direction,
                "",
                v.posting_date,
                party_state=ctin[:2],
                place_of_supply=v.place_of_supply,
                lines=specs,
            ),
            ledger.company_state,
            as_filed=True,
        )
        items = [
            {
                "num": i,
                "rt": float(c.spec.rate),
                "txval": c.spec.taxable_paise / 100,
                "igst": c.igst / 100,
                "cgst": c.cgst / 100,
                "sgst": c.sgst / 100,
                "cess": 0.0,
            }
            for i, c in enumerate(filed, start=1)
        ]
        value = sum(c.total for c in filed) / 100
        period = return_period(inv_date)
        supplier = by_period[period].setdefault(
            ctin,
            {
                "ctin": ctin,
                "trdnm": v.party_name,
                "supprd": period,
                "supfildt": date(inv_date.year, inv_date.month, 1)
                .replace(day=11)
                .strftime("%d-%m-%Y")
                if inv_date.month != 12
                else f"11-12-{inv_date.year}",
                "inv": [],
            },
        )
        supplier["inv"].append(
            {
                "inum": v.invoice_no,
                "typ": "R",
                "dt": inv_date.strftime("%d-%m-%Y"),
                "val": round(value, 2),
                "pos": v.place_of_supply,
                "rev": "Y" if v.is_rcm else "N",
                "itcavl": "Y",
                "rsn": "",
                "srctyp": "",
                "irn": "",
                "irngendate": "",
                "items": items,
            }
        )
    for period, suppliers in sorted(by_period.items()):
        doc = {
            "data": {
                "gstin": ledger.company_gstin,
                "rtnprd": period,
                "version": "1.0",
                "docdata": {"b2b": list(suppliers.values()), "cdnr": []},
            }
        }
        (folder / f"{period}.json").write_text(
            json.dumps(doc, indent=1, default=str), encoding="utf-8"
        )
    return folder
