# fin-audit-gst

Automated financial audit, anomaly detection and GST compliance engine for Indian
ledgers (Tally, Zoho Books, SAP, GSTR-2B).

Built for a CA firm auditing many clients: every record carries a `client_id`, a
dataset can only ever hold one client, and each client is audited separately.

**Status: Phase 2 complete** — ingestion (Tally XML / Day Book / ledger masters, Zoho
Books, GSTR-2B, generic CSV), party resolution, netting, settlement matching, recurring
series, and 28 detectors including TDS, cash limits, MSME 45-day, e-invoice IRN and
edit-log checks. Scoring, review store and the CA/client portals come in Phase 3; GST
classification and GSTR-1 / 3B exports in Phase 4. Design decisions are in `docs/`.

## Quick start

```bash
uv sync                                   # Python 3.11+
uv run audit-engine check-config          # validate YAML config
uv run audit-engine generate --out data/synthetic/demo --clients 3 --scale 0.2
uv run audit-engine audit data/synthetic/demo/CLT001                 # canonical Parquet
uv run audit-engine audit data/synthetic/demo/CLT001 --source tally  # from the Tally XML
uv run pytest                             # about 140 tests, ~30 s
uv run ruff check src tests && uv run mypy src tests
```

`generate` at `--scale 1.0` writes about 51,000 vouchers (36,000 lines) per client for
FY 2024-25 and FY 2025-26 in about 13 seconds; `audit` on that runs in about 16 seconds.
With `--clients N` (up to 3 demo companies) each client gets its own folder:

```
data/synthetic/demo/CLT001/
  client.json     client profile: id, GSTINs, state, aggregate turnover, TAN
  canonical/      vouchers, voucher_lines, parties, employees (.parquet)
  erp/            tally_vouchers.xml, tally_daybook.csv, tally_ledger_masters.csv,
                  employee_master.csv, zoho_sales_invoices.csv, gstr2b/<MMYYYY>.json
  ground_truth/   labels.parquet / labels.csv   (never fed to the engine)
  audit/          written by `audit`: flags.csv, detector_runs.csv, quarantine.csv,
                  recall_by_kind.csv (synthetic data only)
```

## Detection results (Phase 2, synthetic data)

Full-scale client CLT001 (51,458 vouchers, seed 42): **1,508 of 1,512 labelled
anomalies caught (99.7%)** across the 29 anomaly types Phase 2 covers; every type is at
96% or better. Ghost vendors and approval collusion (101 labels) need the Phase 3 graph
detectors and are not counted. 1,709 vouchers carry a flag; of the 218 that are not
labelled anomalies, 140 are low-weight weekend/holiday postings and 40 are the original
half of a duplicated payment pair. Whether a flag becomes an alert is decided by
Phase 3 scoring, so these are raw flags, not alerts. Run the check yourself with
`audit-engine audit <folder>`; numbers on real books will be lower and are what the
Phase 4 benchmark is for.

## Layout

```
src/audit_engine/
  domain/        pure types: Voucher + VoucherLine, Party, Employee, Flag, enums,
                 money (Decimal / int paise), GSTIN checksum, FY helpers, frames
  config/        Pydantic models + loader; packaged defaults in config/defaults/
  reference/     holiday calendars (data files a CA can edit)
  ingestion/     adapters (tally_xml, tally_daybook, tally_masters, zoho, gstr2b,
                 generic), validation + quarantine, party resolution, netting
  enrich/        recurring-series tagging, bill-to-payment settlement
  dataset.py     AuditDataset: one client's prepared tables (refuses mixed clients)
  detectors/     plugin detectors by family: rules, recurring, statistical, gst,
                 compliance; graph and ml arrive in Phase 3
  pipeline.py    run detectors for a dataset; workflow.py: folder in, flags out
  scoring/       Phase 3: family-max + noisy-OR risk score, explanations
  review/        Phase 3: flag decisions, whitelists, suppression
  gst/           Phase 4: section classifier, fail-closed gate, GSTR-1 / 3B exporters
  storage/       Phase 3: SQLAlchemy + Alembic, Parquet IO
  reporting/     Phase 3-4: audit report, optional LLM memo with masked PII
  synthetic/     generator, anomaly injectors, ERP-format writers
  benchmark/     Phase 3: precision/recall/FPR, per-type recall, precision@k
  cli.py         typer CLI
apps/api, apps/ui  thin FastAPI / Streamlit wrappers (Phase 4)
config/            your overrides (deep-merged over packaged defaults)
tests/unit, tests/integration, tests/golden
```

## Conventions

- **Money** is `Decimal` rupees in models and `int64` paise (`*_paise` columns) in
  dataframes. Never float.
- **Validation checks shape, not business rules.** A bad GSTIN or wrong tax split still
  loads; detectors report it. Unparseable rows go to quarantine (Phase 2).
- **GST rules are date-effective.** `gst_rules.yaml` holds rate schedules and thresholds
  with `effective_from` / `effective_to` (GST 2.0 from 22-Sep-2025; B2CL ₹1 lakh from
  1-Aug-2024). Verify against current notifications before relying on them for filing.
- **Stable identity.** `Voucher.txn_key` hashes business identifiers only, so review
  decisions survive re-uploads from a different export.
- **Detectors** subclass `BaseDetector`, declare `scope` (`ALL` / `RECURRING` /
  `NON_RECURRING`), `required_columns` and `requires`, and return `Flag`s. Hard rules
  run on every row; only noise-prone statistics skip recurring series. If a source lacks
  what a detector needs (no GSTR-2B, no IRN column, no turnover in the client profile),
  the run log says "not run" and why, rather than reporting a clean pass.
- **Tenancy.** `client_id` is on every voucher, party and employee, and in `txn_key`.
  `AuditDataset` raises `TenantMismatchError` on mixed data; a GSTR-2B file for another
  client's GSTIN is quarantined. Phase 3 storage adds row-level filters: CA staff see
  all (or assigned) clients, a client login sees only its own company's report.

## Configuration

Defaults live in `src/audit_engine/config/defaults/`. To change a value, create the
same file under `config/` (or the folder in `AUDIT_ENGINE_CONFIG_DIR`) with only the
keys you need:

```yaml
# config/audit_rules.yaml
scoring: {alert_threshold: 60}
compliance: {msme: {payment_days: 45}}
```

Client identity (GSTINs, state, turnover for the e-invoice test, TAN) lives in each
client's `client.json`, not in shared config. TDS rates and thresholds, cash limits and
the e-invoice threshold are date-effective entries under `compliance:`; check them
against the current Finance Act and CBIC notifications before relying on them.

## Synthetic data

Ground truth covers 31 anomaly types (the 24 below plus TDS not deducted / short
deducted, cash payments over ₹10,000 a day, cash receipts of ₹2 lakh or more, MSME bills
paid after 45 days, B2B invoices without an IRN, and entries altered months later). The original 24 (exact/fuzzy duplicates and duplicate payments,
shared-bank vendors, threshold splitting, round-number and fabricated-amount vendors,
ghost vendors linked to employees, RSF outliers, GST split/rate/amount errors, invalid
GSTINs, missing-in-2B, Rule 37 unpaid bills, off-hours postings, recurring creep / drift
/ double billing, SoD, approval-limit breach, approval collusion, backdated and missing
invoice numbers) at about 2.5% of vouchers. Each label lists the rule codes a detector
is expected to raise.

It also plants legitimate look-alikes so benchmarks are honest: advance + balance
payments, provision reversals, sales returns and purchase returns, round-sum cash
contras, rate-contract suppliers billing identical amounts, year-end bulk buying and
weekend closing entries, and contractual April rent escalations.
