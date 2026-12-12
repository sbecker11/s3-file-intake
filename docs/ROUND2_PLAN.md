# Round two: Synthea healthcare-claims analytics

Status: **in progress** — all six steps built on branch `round2-generator`, and the Level 5 independent review's 7 findings fixed
(run snapshots in gold, gold location, weekly-run dead-man alarm, FAILED metric, report totals, fault size, API
quota); remaining: deploy, enable GitHub Pages and install the launchd job on mini1 (see `docs/DEPLOY.md`). Decided by Shawn on 2026-12-10. Round one (the intake pipeline) must be
deployed and pass `make smoke` before round two starts.

## Decisions
| Topic | Decision |
|---|---|
| Push ownership | **mini1** (Apple M4) owns this repository; HomeOffice keeps an edit-only copy. See `~/CLAUDE.md` → Push access. |
| Repository visibility | **Public** (synthetic data only; free GitHub Actions minutes) |
| Report publishing | **GitHub Pages** |
| Generator schedule | **Weekly** launchd job on mini1, plus on demand |
| Gold table format | **Plain Parquet** (Hive-style partitions), not Iceberg |
| Data source | **Synthea** (Apache-2.0, MITRE), pinned release, fixed seed, ~100 patients per run, CSV + FHIR R4 |

## Where things run
| Work | Runs on |
|---|---|
| Code, tests, cross-testing agents, independent review | Claude cloud session |
| `sam build`, `sam local invoke`, Docker, full local test runs (native arm64 = Lambda arm64) | mini1 |
| `sam deploy`, smoke test | mini1 (AWS credentials live there) |
| Synthea generation → uploader + fault injector → dbt build/test → BI report | mini1, chained, weekly via launchd (`RunAtLoad` + `StartCalendarInterval` so a missed run catches up on wake) |
| Lint, unit tests, `sam validate` on every push; manual "run everything" fallback | GitHub Actions |
| HomeOffice (2019 Intel) | editing only; off the critical path |

## What gets built
1. **Medallion layout** — `incoming/` → `bronze/` (transition to Glacier Instant Retrieval at 30 days instead of
   expiring); `processed/` → `silver/<table>/dt=YYYY-MM-DD/<file_id>.jsonl`, where `<table>` is the Synthea file
   stem (`patients`, `encounters`, `conditions`, `claims`, `claims_transactions`, …) or `fhir_bundles`;
   `quarantine/` unchanged. **Built.** `incoming/` keeps its name and acts as bronze (no extra copy).
2. **Catalog and query** — Glue Data Catalog database and silver tables with partition projection (no crawlers);
   an Athena workgroup with a results location and a per-query bytes-scanned limit as a cost guard. **Built**
   (columns from `schemas/silver_tables.json`; verify with `scripts/check_silver_schema.py`).
3. **Data generator** (`generator/`) — script that downloads the pinned Synthea jar, runs it with a seed and
   population, then a Python uploader sends each file through `POST /uploads` + presigned PUT (with `size`);
   a fault injector corrupts ~10 % of files (drop data rows, break JSON, invalid UTF-8, oversize) so the
   quarantine path and alerts get exercised. **Built** — see `generator/README.md` (filename convention
   `<table>__<run_id>__part<NNN>.<ext>`, pieces ≤ MaxFileBytes, manifest per run).
4. **Gold layer** (`analytics/`, dbt-athena) — staging models over silver; marts written as Parquet to `gold/`:
   `claims_by_payer_month`, `encounters_monthly`, `top_conditions`, `pipeline_quality` (files and quarantine
   reasons by day). dbt tests: `not_null`, `unique`, `relationships`, `accepted_values`, source freshness.
   **Built** (`make dbt-build`). `pipeline_quality` is read by the report straight from the DynamoDB status-index
   instead of a dbt mart, since file statuses are not in silver.
5. **BI report generator** (`report/`) — Python job that runs Athena queries against `gold/` and renders a static
   HTML report with charts; published to GitHub Pages. **Built** as `bi_report/` (`make report` → `site/`); the
   name avoids clashing with the `report` Lambda package. Pages publishing comes with step 6.
6. **Monitoring** — CloudWatch embedded-metric-format custom metrics (files by status, records per table) added
   to `IntakeDashboard`. **Built**: `FilesByOutcome` (PROCESSED/QUARANTINED/FAILED, emitted by Transform,
   Quarantine and Failure because the state machine writes terminal statuses directly), `RecordsWritten` by table,
   `FilesQuarantined` by reason. Publishing (`scripts/publish_report.sh`) and the weekly job
   (`scripts/weekly_run.sh`, `ops/launchd/`) are built too.

## Testing requirements (extends CONTRACT.md levels)
- Level 1: lint, `cfn-lint`, `sam validate --lint`, template tests for the new Glue/Athena resources and prefixes.
- Level 2: unit tests for the uploader, fault injector, silver partitioning in Transform, and the report renderer
  (written cross-agent, from the contract).
- Level 3: integration test running a small committed sample of Synthea files end to end against moto.
- Level 3b: `dbt build` (models + tests) against Athena on mini1; `dbt parse` and `dbt compile` in CI.
- Level 4: extended smoke test plus one full generator → dbt → report run on mini1.
- Level 5: independent review agent.

## Build method (same as round one)
Lead writes the shared design (contract v2: prefixes, partition layout, Glue schemas, dbt sources, report spec,
tests) → three agents in parallel with cross-testing (A: pipeline changes + generator; B: dbt + report;
C: workflows, launchd job, docs) → lead integrates → independent review → Shawn (or a Claude session on mini1)
deploys and runs it on mini1.

## Expected cost
A few dollars a month at this scale: Athena per data scanned (pennies), the $1/month KMS key, alarms and the
dashboard; GitHub Actions and Pages free for a public repository. See the pricing spreadsheet shared in the
build session for details.
