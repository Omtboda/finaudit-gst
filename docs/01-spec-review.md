# Spec & structure review: GST audit and anomaly engine

Status: proposal for shyam to agree before Phase 1. Nothing is built yet.

The spec is strong: deterministic-first, explainable, plugin detectors, an approval gate, and an honest benchmark. The changes below fall into three groups: (A) things that would produce **wrong results** if built as written, (B) data-model gaps that would force a rewrite later, and (C) structural cleanups. Each item says what to change and why.

---

## A. Correctness issues (would give wrong answers)

### A1. GST slabs are out of date and must be date-effective
GST 2.0 took effect on **22 Sep 2025**: the main slabs are now 5% and 18%, with a 40% rate for luxury/sin goods, and 12%/28% largely removed; compensation cess was withdrawn for most goods. Any FY 2025-26 ledger straddles both regimes, so a hard-coded `[5, 12, 18, 28]` list will flag every valid post-September 40% invoice and miss nothing useful.
**Change:** `gst_rules.yaml` holds rate tables with `effective_from` / `effective_to`, and the tax-math check looks up the slab set valid on the `invoice_date`. Same for the B2CL threshold (₹2.5 lakh before Aug 2024, ₹1 lakh after) and other thresholds. Also allow the special rates (0.1%, 0.25%, 1.5%, 3%) and `cess`.

### A2. Intra vs inter-state is decided by place of supply, not the vendor's GSTIN alone
CGST+SGST vs IGST depends on the **supplier's state vs the place of supply (POS)**. For purchases that is vendor state vs our state/POS; for sales it is our state vs the buyer's POS. SEZ supplies are always IGST, and so are exports.
**Change:** add `company_gstin` (our own, since many companies have several GSTINs) and `place_of_supply` to the schema; the tax-math check compares those.

### A3. Hard "Track A only / Track B only" split creates a fraud hole
As written, a row tagged recurring skips exact duplicates, SSD, SoD, threshold splitting and GST math. A fraudster who sets up a tidy monthly "retainer" for a ghost vendor would be exempt from the very checks that catch it, and a duplicated rent invoice would skip the duplicate check.
**Change:** only the **noise-prone statistical tests** (Benford, round numbers, last-two-digits, global/peer Z-score) are skipped for recurring rows. Hard rules (duplicates, SoD, GST math, GSTIN, graph) run on everything. Each detector declares its scope as data (`scope = ALL | RECURRING | NON_RECURRING`) instead of living in a track folder (see C2).

### A4. Silent exclusion at the approval gate under-reports tax
If a real sale is "REJECTED" or still "PENDING", dropping it from GSTR-1 doesn't remove the liability; it files a wrong return. Also, at 50k rows a CA will only ever review the flagged few hundred, so "export only APPROVED" means almost nothing gets exported.
**Change:** separate two ideas that the spec merges into one `review_status`:
- **Flag review** (per flag): `OPEN`, `CONFIRMED_ISSUE`, `FALSE_POSITIVE`, `WHITELISTED`.
- **Filing status** (per transaction): `AUTO_CLEARED` (never crossed the alert threshold), `CA_APPROVED`, `HELD`, `EXCLUDED` (with a mandatory reason, e.g. fake invoice confirmed).
The gate **fails closed**: export is blocked while any above-threshold row is still open, and every export ships with a reconciliation sheet (books total vs exported total vs excluded rows with reasons).

### A5. Statistical tests on `(party_id, gl_account)` groups will mostly be untestable
Benford needs hundreds of values per group to mean anything; most vendor/GL groups will have 10–50 invoices. Chi-square also rejects almost everything at large n.
**Change:** run digit tests at GL / company level always, and at vendor level only above a configurable minimum (default ~300 for first-digit, more for first-two). Use Nigrini's MAD conformity bands as the primary verdict, chi-square as secondary. These are **population** findings: they flag a vendor or GL, not a voucher, so the `Flag` needs a `target` of `VOUCHER | PARTY | GROUP` and the risk engine passes only a small weight down to the rows.

### A6. Additive risk weights double-count and saturate
Exact duplicate (+60), fuzzy duplicate, and SSD will all fire on the same pair, so one event scores 100+. Clipping at 100 then makes everything bad look equally bad.
**Change:** group flags into families (duplicates, controls, GST, statistical, graph, ML); take the **max within a family**, then combine families with noisy-OR: `score = 100 × (1 − Π(1 − wᵢ))`. Bounded, monotone, no double counting, still fully explainable. Weights stay in `audit_rules.yaml`.

### A7. Fuzzy name normalisation can hide ghost vendors
Auto-merging "Mehta Traders" with "Mehta Traders Pvt Ltd" is exactly how a duplicate vendor master hides. 
**Change:** never overwrite names. Identity is resolved by GSTIN → PAN → bank account → fuzzy name, and stored as `party_cluster_id` alongside the raw name. Two masters in one cluster with **different bank accounts** becomes a flag in its own right.

### A8. Detectors must declare required fields and say when they didn't run
Tally Day Book exports usually have a date but no posting time, often no `created_by`/`approved_by`. "Outside business hours" or SoD would silently pass every row.
**Change:** each detector declares `required_columns`; the pipeline skips it when data is missing and records "not run: field X absent" in the report. An auditor needs to know a check was not performed.

---

## B. Data-model gaps (would force a rewrite later)

### B1. Header + lines, not one flat row
An Indian invoice often carries several HSN codes and rates. A single `gst_rate` / `hsn_sac_code` per voucher can't produce a valid GSTR-1 (which is invoice → rate-wise items) or the HSN summary.
**Change:** `Voucher` (header: ids, dates, party, totals, doc type) + `VoucherLine` (HSN/SAC, rate, taxable value, CGST/SGST/IGST/cess). Party and Employee are separate masters.

### B2. Tally is double-entry; ingestion is not a column rename
A Tally voucher is several ledger lines (party Dr, purchase Cr, CGST Cr, SGST Cr…). Turning that into header + lines needs real logic.
**Change:** one **adapter** per source (`tally.py`, `zoho.py`, `gstr2b.py`, `generic.py`), each using YAML only for column names/aliases. The UI manual mapping produces a `generic` mapping profile saved to the DB.

### B3. More document and supply types
`SALE | PURCHASE` is too narrow. Duplicate **payments** are the most common real fraud, and contra netting needs bank entries.
**Change:** `voucher_type`: `SALES_INVOICE, PURCHASE_INVOICE, CREDIT_NOTE, DEBIT_NOTE, PAYMENT, RECEIPT, JOURNAL, CONTRA, EXPENSE_CLAIM, ADVANCE`. Add `supply_type`: `TAXABLE, NIL, EXEMPT, NON_GST, EXPORT_WPAY, EXPORT_WOPAY, SEZ_WPAY, SEZ_WOPAY, DEEMED_EXPORT`. Add `original_invoice_no/date` for notes, and `itc_category` for purchases.

### B4. Stable transaction identity across uploads
"Persistent memory across uploads" needs a way to recognise the same voucher next month. Row numbers change on every upload.
**Change:** `txn_key = hash(company_gstin, source, voucher_type, voucher_no, fy, party key)`. Review decisions and whitelists attach to `txn_key` / party / rule, not to row ids. Whitelists get an optional expiry and the CA's name.

### B5. Inputs vs outputs kept apart
`risk_score`, `flags`, `review_status` should not sit on the ingested record. Store them in run-scoped result tables keyed by `(run_id, txn_key)`, so re-running a config change never mutates source data and every run is reproducible.

### B6. Money as Decimal, never float
Paise-level rounding matters for GST math and portal totals. Use `Decimal` in schemas and integer paise in dataframes; tax-math tolerance configurable (default ±₹1 per line).

### B7. GST coverage the spec is missing
- **GSTR-2B reconciliation.** The spec ingests 2B but never uses it. Matching the purchase register to 2B (missing in 2B, value/GSTIN mismatch, wrong period) is the single most useful check for a CA, since ITC is only allowed if it appears in 2B (s.16(2)(aa)). Recommend adding it as a detector family in Phase 2 or 3.
- **GSTR-1 sections:** add `EXP`, `SEZ` (inside B2B with SEZ flags), `CDNUR`, `AT`/`ATADJ` (advances), `DOC_ISSUE` (Table 13), and the HSN summary split into **B2B and B2C** (Table 12 change from 2025). Keep nil / exempt / non-GST distinct.
- **GSTR-3B** should be tagged to actual tables (3.1(a)–(e), 4A(1)–(5), 4B(1)/(2), 4D, 5) rather than three labels.
- **ITC timing checks:** 180-day payment rule (Rule 37) and the s.16(4) time limit are cheap, high-value flags.
- Real GSTIN validation: base-36 mod-36 checksum, plus non-standard GSTINs (UIN, TDS/TCS, NRTP) that don't follow the PAN pattern.
- **"Filing-ready" honesty:** our GSTR-1 JSON must be validated against the GSTN offline-tool schema in tests. Until then we call it "portal-format JSON", not filing-ready.

### B8. Calendar and sequence realism
Many Indian firms work six days and some work Sundays; holidays vary by state. Use a configurable **working calendar** per company (weekly offs, state holiday files per year). Invoice series reset each FY and vary by prefix, so gap and backdating checks run **per series per FY**.

---

## C. Structural changes

### C1. Proposed tree

```
fin-audit-gst/
├── pyproject.toml                 # uv, ruff, mypy --strict, pytest
├── README.md  .env.example  Dockerfile  docker-compose.yml
├── config/                        # user overrides only (gitignored local.yaml)
├── data/                          # raw/ processed/ exports/ (all gitignored)
├── src/audit_engine/
│   ├── domain/                    # pure: no IO
│   │   ├── models.py              # Voucher, VoucherLine, Party, Employee (Pydantic)
│   │   ├── enums.py               # VoucherType, SupplyType, GstSection, statuses
│   │   ├── flags.py               # Flag, FlagTarget, Severity
│   │   ├── money.py               # Decimal/paise helpers, rounding
│   │   └── gstin.py               # format + checksum, state codes
│   ├── config/
│   │   ├── loader.py              # merge packaged defaults + user overrides, validate
│   │   ├── models.py              # Pydantic models for every YAML
│   │   └── defaults/              # audit_rules.yaml, gst_rules.yaml, erp_mappings.yaml
│   ├── reference/                 # state_codes.csv, holidays/<year>.yaml, rcm/blocked ITC lists
│   ├── ingestion/
│   │   ├── adapters/              # tally.py, zoho.py, gstr2b.py, generic.py
│   │   ├── validate.py            # vectorised checks + quarantine table
│   │   ├── normalize.py           # dates, FY, party clustering
│   │   └── netting.py             # reversals, credit notes, contra
│   ├── enrich/
│   │   └── recurring.py           # recurring series tagging
│   ├── detectors/
│   │   ├── base.py  registry.py   # BaseDetector (scope, required_columns), auto-registry
│   │   ├── rules/                 # duplicates, ssd, splitting, controls, sequence, timing
│   │   ├── recurring/             # frequency, amount_creep, date_drift
│   │   ├── statistical/           # benford, last_two, rsf, mad_zscore, round_numbers
│   │   ├── gst/                   # tax_math, gstin, itc_timing, gstr2b_recon
│   │   ├── graph/                 # ghost_vendor, approval_collusion
│   │   └── ml/                    # isolation_forest (xgb_shap later)
│   ├── scoring/                   # risk.py (noisy-OR), explain.py
│   ├── review/                    # decisions, whitelists, suppression
│   ├── gst/
│   │   ├── classify.py            # header/line → GSTR-1 / 3B tables
│   │   ├── gate.py                # fail-closed gate + reconciliation
│   │   └── export/                # gstr1_json.py, gstr3b_xlsx.py
│   ├── storage/                   # SQLAlchemy 2.0 models, repository, parquet io, migrations
│   ├── reporting/                 # audit report, optional LLM memo (masked PII)
│   ├── synthetic/                 # generator, anomaly injectors, ERP-format writers
│   ├── benchmark/                 # metrics, per-detector recall, precision@k
│   ├── pipeline.py                # run(stages) → RunResult; each stage a pure function
│   └── cli.py                     # typer: generate / audit / benchmark / export
├── apps/
│   ├── api/                       # FastAPI, thin
│   └── ui/                        # Streamlit, thin
└── tests/
    ├── unit/  integration/
    ├── golden/                    # small hand-checked ledgers + expected flags/JSON
    └── benchmark/test_thresholds.py  # asserts metrics don't regress
```

### C2. Reasoning for each structural change
- **Detectors by family, not by track.** Track is a property of a detector (A3), not a place in the tree. Families group related code and shared helpers (e.g. Benford and last-two-digits share digit extraction).
- **`core/` split into `domain/`, `config/`, `storage/`.** `core` becomes a grab-bag. Keeping `domain` free of IO means detectors and tests never touch a database.
- **Packaged default config.** Root-level `config/` breaks once installed or in Docker. Defaults ship in the package (loaded via `importlib.resources`); the root folder holds only overrides, validated on load so a typo fails fast.
- **`reference/` data.** State codes, holiday calendars, RCM and blocked-credit lists change yearly and are data, not rules.
- **Generator moves to `src/audit_engine/synthetic/`.** Code under a gitignored `data/` folder is awkward to import from tests. It also writes output **in Tally/Zoho shapes**, so ingestion is exercised on realistic files, and labels go in a **separate ground-truth file** that the engine never sees.
- **Benchmark code moves out of `tests/`.** `tests/` asserts; `benchmark/` measures. A small pytest guard fails CI if F1 or FPR regress.
- **`review/` as its own module.** Human decisions, whitelists and suppression are a domain of their own, not part of scoring.
- **`cli.py` first.** Phases 1–3 need a way to run things before the API/UI exist, and it is the thinnest possible wrapper.
- **`api/` and `ui/` under `apps/`.** Makes it obvious they hold no business logic.
- **`golden/` tests.** Small hand-verified ledgers (e.g. 30 rows) with exact expected flags and exact GSTR-1 JSON. These catch more real bugs than the 50k synthetic run.

### C3. Smaller recommendations
- Pydantic v2 for configs and API; vectorised pandas checks for the 50k-row validation, with a **quarantine** table of rejected rows and reasons instead of failing the upload.
- SQLAlchemy 2.0 + Alembic from day one so SQLite → PostgreSQL is a config change.
- ML features computed **point-in-time** (days-since-last-invoice uses only earlier rows). XGBoost/SHAP deferred until real CA decisions exist as labels; training only on synthetic labels would just learn our injector.
- Benchmark reports **per-anomaly-type recall** and **precision@k** (what a CA actually reviews), not only overall F1. Generator is seeded.
- Amount-creep baseline re-anchors after an approved escalation (annual rent hikes of 5–10% are normal).
- LLM memo gets masked PAN/bank/phone values.

---

## D. Revised Phase 1 scope (if agreed)
1. Repo skeleton: `pyproject.toml` (uv, ruff, mypy strict, pytest), the tree above with empty modules.
2. `domain/`: models, enums, Flag contract, money helpers, GSTIN checksum, with unit tests.
3. `config/`: three default YAMLs with Pydantic models and date-effective GST rates.
4. `reference/`: state codes, a sample holiday calendar.
5. `synthetic/`: seeded generator (masters, sales, purchases, payments, recurring series, notes), anomaly injectors for every detector, legitimate messy cases, writers for canonical Parquet + Tally-style + Zoho-style CSV, separate labels file.
6. `cli.py generate` and a smoke test.

Not in Phase 1: ingestion adapters, detectors, DB.
