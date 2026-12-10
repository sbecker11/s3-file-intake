# s3-file-intake — build contract

This file, `template.yaml`, `statemachine/intake.asl.json`, `src/common/` and `tests/conftest.py`
are the **shared design**. They are read-only for build agents: if one of them must change,
report the change instead of making it.

## Flow

```
upload (POST /uploads presigned URL, or direct PUT) → s3://<bucket>/incoming/<file_id>/<filename>
  → S3 "Object Created" event on EventBridge → IngestFunction
      → DynamoDB record (RECEIVED → QUEUED) + SQS message
  → IntakeQueue (DLQ after 3 receives) → DispatchFunction → Step Functions execution (record → PROCESSING)
      Classify → valid?  yes → Transform → DynamoDB PROCESSED (state machine)
                          no → Quarantine → DynamoDB QUARANTINED → SNS "file quarantined" (state machine)
      any task error → DynamoDB FAILED (state machine) → Fail
  → execution FAILED/TIMED_OUT/ABORTED event on EventBridge → FailureFunction → FAILED + SNS alert
GET /files/{fileId} → StatusFunction
daily 14:00 UTC (EventBridge Scheduler) → ReportFunction → SNS summary
```

## Conventions (all functions)

- Python 3.12, handler `handler(event, context)` in `src/<name>/app.py`, package `src/<name>/__init__.py` (empty).
- Use `common.aws.client(...)` / `common.aws.table(...)` for boto3 access (never module-level clients),
  `common.config` for environment variables, `common.keys` for S3 keys, `common.records` for DynamoDB.
- Log with `logging.getLogger(__name__)`, level INFO, one structured line per decision
  (`logger.info("queued", extra={...})` is fine; Lambda's JSON log format is on).
- Never log file contents.
- Raise on unexpected AWS errors (let Lambda / Step Functions retry), except where a section says otherwise.

## S3 layout

| Prefix | Written by | Lifecycle (template) |
|---|---|---|
| `incoming/<file_id>/<filename>` | client (presigned URL) | expires after 7 days |
| `processed/<file_id>/<stem>.jsonl` (`.txt` keeps its name) | TransformFunction | to STANDARD_IA after 30 days |
| `quarantine/<file_id>/<filename>` | QuarantineFunction | expires after 90 days |

Bucket: versioned, SSE-S3, public access blocked, TLS-only policy, non-current versions expire after 30 days.
Use `common.keys` for every key; `parse_incoming_key` returns `file_id=None` for keys not shaped
`incoming/<uuid>/<filename>`.

## DynamoDB record (`FilesTable`, key `file_id`)

| Attribute | Type | Set by |
|---|---|---|
| `file_id` | S (uuid4) | Ingest |
| `status` | S: RECEIVED, QUEUED, PROCESSING, PROCESSED, QUARANTINED, FAILED | all |
| `bucket`, `key`, `filename` | S | Ingest |
| `version_id` | S ("" if unversioned) | Ingest |
| `etag` | S | Ingest |
| `size` | N | Ingest |
| `received_at`, `updated_at` | S, `common.records.now_iso()` (state machine uses `$$.State.EnteredTime`) | Ingest / every update |
| `execution_arn` | S | Dispatch |
| `format` | S: csv, json, jsonl, txt, unknown | state machine |
| `output_key`, `records` (N) | | state machine (PROCESSED) |
| `quarantine_key`, `reason` | S | state machine (QUARANTINED) |
| `error`, `cause` | S | state machine / Failure (FAILED) |

GSI `status-index`: hash `status`, range `updated_at`.

## Step Functions execution input (built by Dispatch, consumed by every task)

```json
{"file_id": "…", "bucket": "…", "key": "incoming/<file_id>/<filename>", "filename": "data.csv",
 "version_id": "…", "size": 123, "etag": "…"}
```
Tasks receive the whole state as their event. By the time Transform/Quarantine run, the state also
has `"classification": {"valid": bool, "format": str, "reason": str|null}`.

---

## Agent A — processing path

### `ingest` — trigger: EventBridge S3 "Object Created" (`detail.object.key` starts with `incoming/`)
1. Read `detail.bucket.name`, `detail.object.key`, `size`, `etag`, `version-id` (may be absent → "").
   If the key contains `%` or `+`, resolve it with HeadObject: use it as-is if that object exists, else its
   `unquote_plus` form (EventBridge may deliver URL-encoded keys for direct uploads).
2. `file_id, filename = keys.parse_incoming_key(key)`; if `file_id` is None use
   `keys.direct_upload_file_id(bucket, key)` (stable per object, so duplicate events are detected).
   Ignore (return `{"status": "ignored"}`) keys ending in `/` (folder markers).
3. `records.put_new({... status RECEIVED, received_at=updated_at=now ...})`. If it returns False, read the
   record: if it is still RECEIVED for the same version (an earlier attempt failed before step 5), continue
   and send again (Dispatch is idempotent); otherwise return `{"status": "duplicate", "file_id": ...}`.
4. Send one SQS message to `QUEUE_URL` whose body is the execution-input JSON above.
5. `records.set_status(file_id, QUEUED, expected=(RECEIVED,))` (forward-only). Return `{"status": "queued", ...}`.

### `dispatch` — trigger: SQS batch, `ReportBatchItemFailures`
For each record: parse body; `start_execution(stateMachineArn=STATE_MACHINE_ARN, name=<name>, input=body)`
where `<name>` is `f"{file_id}-{version_id or etag}"` with characters outside `[A-Za-z0-9_-]` replaced by
`_`, truncated to 80. `ExecutionAlreadyExists` counts as success (idempotent). On success
`records.set_status(file_id, PROCESSING, expected=(RECEIVED, QUEUED), execution_arn=arn)` (skip the update for an already-existing execution).
Any other exception for a record → add `{"itemIdentifier": messageId}` to failures; a malformed body
(bad JSON / missing file_id) is logged and **dropped** (not retried). Return `{"batchItemFailures": [...]}`.

### `classify` — Step Functions task (input: execution input)
Return `{"valid": bool, "format": "csv"|"json"|"jsonl"|"txt"|"unknown", "reason": str|None}`;
`format` comes from the extension (it is "unknown" only when the extension is not allowed), also for
invalid results; `reason` is a
short machine-friendly string when invalid (e.g. `"extension_not_allowed"`, `"too_large"`, `"empty"`,
`"invalid_csv"`, `"invalid_json"`, `"invalid_jsonl"`, `"not_utf8"`) and `None` when valid.
Rules, in order: extension (from `filename`) must be in `config.allowed_extensions()` else `format`
"unknown"; `size` > `config.max_file_bytes()` → too_large; size 0 → empty; fetch the object
(`VersionId` when non-empty), must decode as UTF-8; csv: header row + ≥1 data row and consistent column
count (python `csv` module); json: `json.loads` must give an object or an array of objects; jsonl: every
non-blank line a JSON object; txt: any UTF-8 text. Never raise for bad content — return invalid.

### `transform` — Step Functions task (input: state with `classification.valid == true`)
Write `keys.processed_key(file_id, filename, format)`:
csv → one JSON object per data row keyed by header; json object → 1 line; json array → one line per element;
jsonl → re-serialised compact lines (blank lines dropped); txt → byte copy. Output content type
`application/x-ndjson` (txt: `text/plain`). Put with `Metadata={"source-key": quote(key, safe="/"),
"source-version": version_id, "file-id": file_id}` (S3 metadata must be ASCII, so the key is URL-encoded).
Return `{"output_key": str, "records": int}` (txt: number of lines).

### `quarantine` — Step Functions task (input: state with `classification.valid == false`)
`copy_object` source (with VersionId when present) → `keys.quarantine_key(file_id, filename)` with
`TaggingDirective="REPLACE"`, `Tagging="reason=<reason>&file-id=<file_id>"` (URL-encode values).
Return `{"quarantine_key": str}`.

## Agent B — API, schedule and failure path

### `upload_url` — `POST /uploads` (API key required)
Body JSON `{"filename": str, "size": int}` (base64 bodies are decoded). `size` is required, 1..MAX_FILE_BYTES
(400 `{"error": "invalid_size", ...}` otherwise) and is signed into the URL as Content-Length. 400 if the body is missing, not a JSON object,
or has no string `filename`; 400 `{"error": "extension_not_allowed", "message": "...", "allowed_extensions": [...]}`
if the extension of the sanitised filename is not allowed. Otherwise `file_id = keys.new_file_id()`,
`key = keys.incoming_key(file_id, filename)`, presigned `put_object` URL (Bucket, Key, ContentLength) from
`aws.s3_presign_client()` (SigV4, regional virtual-hosted endpoint), expiring in 900 s.
Respond 201 `{"file_id", "key", "upload_url", "expires_in": 900, "method": "PUT", "size"}` via `common.http`.

### `status` — `GET /files/{fileId}`
400 if `fileId` is not a uuid (`keys.is_file_id`); 404 `{"error": "not_found"}` if no record; else 200 with
`records.to_json(item)` restricted to: file_id, status, filename, size, format, records, output_key,
quarantine_key, reason, error, received_at, updated_at (omit missing ones).

### `report` — EventBridge Scheduler, daily
Count records per status with `updated_at` in the last 24 h by querying `status-index` once per status in
`records.STATUSES` (`KeyConditionExpression` status = :s AND updated_at >= :since; paginate).
Publish to `TOPIC_ARN` with Subject `"s3-file-intake daily report"` and Message = JSON
`{"event": "daily.report", "since": iso, "until": iso, "counts": {status: n, ...}, "total": n}`.
Return the same dict.

### `failure` — EventBridge "Step Functions Execution Status Change" (FAILED, TIMED_OUT, ABORTED)
Parse `detail.input` (JSON string) for `file_id`; if missing/unparseable, log and still publish an alert
with `file_id: null`. If the record exists and is not already FAILED/PROCESSED/QUARANTINED,
`records.set_status(file_id, FAILED, expected=(RECEIVED, QUEUED, PROCESSING), error=detail.error or detail.status,
cause=(detail.cause or "")[:1000])`. If the record is already FAILED with an `error` (written by the state
machine's MarkFailed, which records the failing step's Error and Cause), the alert uses that error and cause.
Publish Subject `"s3-file-intake: processing failed"`, Message JSON
`{"event": "file.failed", "file_id", "status": detail.status, "execution_arn", "error", "cause"}` with the same
`error` and truncated `cause` written to the record. A record that disappears before the update is logged, not raised.
Return that message dict.

## Agent C — delivery
See the Agent C brief: CI, README, docs/DEPLOY.md, samconfig.toml, Makefile. Must match `template.yaml`
parameter names, outputs and resource names exactly.

## Testing requirements

Every level below must pass before the project is called done. CI (Agent C) runs levels 1–3 on every
push and pull request; level 4 runs after a real deployment.

### Level 1 — static checks (CI, every push)
| Check | Command | Pass condition |
|---|---|---|
| Lint | `ruff check src tests` | no findings |
| Template lint | `cfn-lint template.yaml` | no errors or warnings |
| SAM validation | `sam validate --lint` | template valid |
| Build | `sam build` | all functions build |
| Template tests | `tests/unit/test_template.py` (shared design, written by the lead) | see below |

`test_template.py` asserts, from the parsed template and ASL: every `Handler` resolves to an existing
`src/<name>/app.py` with a `handler` function; every `${…}` in the ASL has a `DefinitionSubstitutions` entry
and vice versa; the bucket has versioning, encryption, public-access block, the TLS-only deny statement and
all six lifecycle rules; the queue has a DLQ with `maxReceiveCount` 3; the API requires an API key and has a
usage plan; no IAM statement uses `Resource: "*"` except the Step Functions log-delivery statement;
S3 permissions are scoped to the prefixes in "S3 layout".

### Level 2 — unit tests (Agents A and B, one file per function)
`tests/unit/test_<name>.py`, using the `tests/conftest.py` fixtures (moto-mocked AWS). Import handlers as
`from <name> import app`. Each file must cover at least the cases listed:

| Function | Required cases |
|---|---|
| ingest | uuid key → record RECEIVED→QUEUED with every Ingest attribute + one queue message equal to the execution input; key without uuid → new file_id assigned; missing `version-id` → `version_id` ""; duplicate event (same version) → `duplicate`, no second message; new version of same key → queued again; folder marker → `ignored` |
| dispatch | one execution per message, record → PROCESSING with `execution_arn`; execution name sanitised and ≤ 80 chars; redelivered message (ExecutionAlreadyExists) → success, no failure entry; malformed body dropped (not in failures); start_execution error → that messageId in `batchItemFailures`, others succeed; mixed batch |
| classify | valid csv/json (object and array)/jsonl/txt → `valid` true with right `format`, `reason` None; each invalid reason in CONTRACT: extension_not_allowed (format unknown), too_large, empty, invalid_csv (no data row; ragged row), invalid_json (syntax; array of non-objects), invalid_jsonl, not_utf8; uses `VersionId` when given; never raises on bad content |
| transform | csv → one JSON object per row keyed by header; json object → 1 line; json array → n lines; jsonl → compact, blank lines dropped; txt → byte copy with `text/plain`; correct key, content type and metadata; `records` count correct |
| quarantine | copy lands at quarantine key with `reason` and `file-id` tags (URL-encoded); source version honoured; returns key |
| upload_url | 201 with file_id, key under `incoming/<file_id>/`, presigned URL for that key, `expires_in` 900; filename sanitised; 400 for missing body, invalid JSON, missing filename, disallowed extension (message lists allowed ones) |
| status | 200 with only the allowed fields, Decimals converted; 404 unknown id; 400 non-uuid id |
| report | counts per status only for records updated in the last 24 h (old records excluded); paginates; publishes the documented Subject and JSON message; returns the same dict; empty table → all zeros |
| failure | FAILED/TIMED_OUT/ABORTED → record FAILED with error/cause (cause truncated to 1000); record already terminal → status unchanged but alert still published; missing or unparseable input → alert with `file_id` null, no exception; unknown file_id → alert, no exception |

Coverage: ≥ 90 % line coverage of each agent's own modules; whole suite gated at 85 % in CI
(`pytest --cov=src --cov-branch --cov-fail-under=85`).

### Level 3 — in-process pipeline test (lead, during integration)
`tests/integration/test_pipeline.py` drives the handlers in order against moto, as the state machine would:
upload → ingest → queue message → dispatch → classify → transform **or** quarantine, applying the same
DynamoDB updates the ASL performs. Two scenarios: a valid CSV ends PROCESSED with the right output object;
an invalid file ends QUARANTINED with a quarantine copy and the documented reason. (moto does not execute
Step Functions definitions; level 4 covers the real state machine.)

### Level 4 — deployed smoke test (Agent C writes, Shawn runs after `sam deploy`)
`scripts/smoke_test.sh <stack-name>`: reads stack outputs and the API key; POSTs `/uploads` twice; PUTs a
valid CSV and an invalid file to the returned URLs; polls `GET /files/{id}` (max 2 minutes) until
PROCESSED and QUARANTINED; checks the processed object exists and the quarantine copy is tagged; prints
PASS/FAIL per step and exits non-zero on any failure. `docs/DEPLOY.md` adds a short manual checklist:
SNS email received for the quarantined file, alarms present, lifecycle rules visible on the bucket.

### Level 5 — independent review (fresh agent, after integration)
Reruns levels 1–3 from a clean checkout, reviews code against this contract, and confirms every feature the
README claims exists in the template or code.
