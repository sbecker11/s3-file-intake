# Synthea data generator

Generates synthetic patients with a pinned Synthea release, splits the output into upload-sized
pieces, adds corrupted copies of about 10 % of them on purpose (the originals still go through intact), and sends every piece through the intake API
(`POST /uploads` with `size`, then a PUT to the presigned URL).

```bash
make generate                          # = generator/run.sh s3-file-intake-dev
SEED=7 POPULATION=200 generator/run.sh # override any setting
```

| Setting | Default | Notes |
|---|---|---|
| Synthea | v4.0.0, `synthea-with-dependencies.jar` | SHA-256 pinned in `run.sh`; cached in `~/.cache/s3-file-intake/` |
| `SEED` | 42 | patient and clinician seed; with the run id, picks which pieces get faulty copies |
| `POPULATION` | 100 | living patients |
| `STATE` | Utah | |
| `REFERENCE_DATE` | today (`YYYYMMDD`) | same seed + same date gives identical data |
| `FAULT_RATE` | 0.10 | faulty copies added, as a share of the real pieces |
| `RUN_ID` | `<REFERENCE_DATE>-s<SEED>` | appears in every upload filename |

Output is CSV (`csv/*.csv`) and FHIR R4 bundles (`fhir/*.json`, including hospital and practitioner
bundles). Each run writes `generator/runs/<run_id>/manifest.json` (git-ignored) listing every piece with
its `file_id`, fault and expected outcome. `run.sh` exits non-zero if any upload errored or a fault
did not behave as planned at upload time. It then runs `generator.verify`, which polls
`GET /files/{id}` until every uploaded piece is terminal and checks it reached the expected status and
quarantine reason (`VERIFY=0` skips this; re-run alone with `make verify RUN_ID=<run_id>`).

## Filename convention (contract v2)

```
<table>__<run_id>__part<NNN>.<ext>        e.g. encounters__20261211-s42__part003.csv
```

- `<table>` is the Synthea CSV stem (`patients`, `encounters`, `claims`, `claims_transactions`, …), or
  `fhir_bundles` for every FHIR file. Transform will read it with `generator.naming.table_from_filename`
  to choose `silver/<table>/dt=YYYY-MM-DD/<file_id>.jsonl`.
- Pieces never exceed `MaxFileBytes` (10 MiB). CSVs are split on record boundaries (quoted newlines kept)
  with the header repeated; FHIR bundles become JSON arrays of their `entry` items, so Transform writes one
  line per entry.

## Faults

Each fault is an extra upload named `<table>__<run_id>__part<NNN>-fault.<ext>`; the real piece is always
uploaded unchanged, so every silver table gets complete data.

| Fault | Applied to | Expected outcome |
|---|---|---|
| `drop_rows` | CSV | header only → `QUARANTINED` / `invalid_csv` |
| `break_json` | JSON | truncated → `QUARANTINED` / `invalid_json` |
| `invalid_utf8` | both | bytes `FF FE FD` inserted → `QUARANTINED` / `not_utf8` |
| `oversize` | both | padded to `MaxFileBytes + 1` → `POST /uploads` 400 `invalid_size` (never stored) |
