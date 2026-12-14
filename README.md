# fin-audit-gst

Automated financial audit, anomaly detection and GST compliance engine for Indian
ledgers (Tally, Zoho Books, SAP, GSTR-2B).

**Status: Phase 1 complete** — domain model, validated config, reference data and a
seeded synthetic ledger generator. Detectors, scoring and GST exports come in
Phases 2–4. Design decisions are recorded in `docs/` (see the spec review).

## Quick start

```bash
uv sync                                   # Python 3.11+
uv run audit-engine check-config          # validate YAML config
uv run audit-engine generate --out data/synthetic/run --seed 42 --scale 1.0
uv run pytest                             # 88 tests, ~3 s
uv run ruff check src tests && uv run mypy src tests
```

`generate` at `--scale 1.0` writes about 51,000 vouchers (35,000 lines) for FY 2024-25
and FY 2025-26 in roughly 8 seconds.

```
data/synthetic/run/
  canonical/      vouchers, voucher_lines, parties, employees (.parquet)
  erp/            tally_daybook.csv, zoho_sales_invoices.csv, gstr2b/<MMYYYY>.json
  ground_truth/   labels.parquet / labels.csv   (never fed to the engine)
  manifest.json
```

## Layout

```
src/audit_engine/
  domain/        pure types: Voucher + VoucherLine, Party, Employee, Flag, enums,
                 money (Decimal / int paise), GSTIN checksum, FY helpers, frames
  config/        Pydantic models + loader; packaged defaults in config/defaults/
  reference/     holiday calendars (data files a CA can edit)
  ingestion/     Phase 2: adapters (tally, zoho, gstr2b, generic), quarantine, netting
  enrich/        Phase 2: recurring-series tagging
  detectors/     plugin detectors by family: rules, recurring, statistical, gst, graph, ml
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
- **Detectors** (Phase 2+) subclass `BaseDetector`, declare `scope`
  (`ALL` / `RECURRING` / `NON_RECURRING`) and `required_columns`, and return `Flag`s.
  Hard rules run on every row; only noise-prone statistics skip recurring series.

## Configuration

Defaults live in `src/audit_engine/config/defaults/`. To change a value, create the
same file under `config/` (or the folder in `AUDIT_ENGINE_CONFIG_DIR`) with only the
keys you need:

```yaml
# config/audit_rules.yaml
company: {gstin: "29AAGCB7383J1Z4", name: "Client Ltd", state_code: "29"}
scoring: {alert_threshold: 60}
```

## Synthetic data

Ground truth covers 24 anomaly types (exact/fuzzy duplicates and duplicate payments,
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
