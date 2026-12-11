# s3-file-intake

A serverless file-intake pipeline on AWS, defined entirely in one AWS SAM template. Clients upload CSV, JSON,
JSON Lines or text files to S3 (through a presigned URL from an API-key-protected REST API, or directly).
Each new object raises an EventBridge event; a Lambda records it in DynamoDB and queues it on SQS; a second
Lambda starts a Step Functions execution that classifies the file, converts valid files to JSON Lines under
`silver/<table>/dt=<date>/`, and copies invalid ones to `quarantine/` with the rejection reason as an object tag. Status is
tracked per file in DynamoDB and exposed through `GET /files/{fileId}`; quarantines, failed executions,
CloudWatch alarms and a daily summary are published to SNS. The project is a portfolio piece built to show
event-driven AWS design, least-privilege IAM and a tested delivery pipeline.

Author: Shawn Becker — [github.com/sbecker11](https://github.com/sbecker11)

## Architecture

```mermaid
flowchart TD
    client([Client])
    api["API Gateway REST API<br/>x-api-key + usage plan"]
    uploadFn["UploadUrlFunction<br/>POST /uploads"]
    statusFn["StatusFunction<br/>GET /files/{fileId}"]
    bucket[("IntakeBucket<br/>incoming/ · silver/ · quarantine/")]
    eb{{"EventBridge<br/>S3 Object Created (incoming/)"}}
    ingest["IngestFunction"]
    table[("FilesTable (DynamoDB)<br/>GSI status-index")]
    queue[["IntakeQueue (SQS)"]]
    dlq[["IntakeDeadLetterQueue<br/>after 3 receives"]]
    dispatch["DispatchFunction<br/>partial batch responses"]
    topic(["AlertsTopic (SNS)"])

    subgraph sfn["IntakeStateMachine (Step Functions)"]
        classify["Classify (Lambda)"]
        valid{"valid?"}
        transform["Transform (Lambda)"]
        markProcessed["DynamoDB: PROCESSED"]
        quarantine["Quarantine (Lambda)"]
        markQuarantined["DynamoDB: QUARANTINED"]
        notify["SNS: file quarantined"]
        markFailed["DynamoDB: FAILED"]
        classify --> valid
        valid -- yes --> transform --> markProcessed
        valid -- no --> quarantine --> markQuarantined --> notify
        classify -. error .-> markFailed
        transform -. error .-> markFailed
        quarantine -. error .-> markFailed
    end

    ebFail{{"EventBridge<br/>execution FAILED / TIMED_OUT / ABORTED"}}
    failureFn["FailureFunction"]
    scheduler{{"EventBridge Scheduler<br/>daily 14:00 UTC"}}
    reportFn["ReportFunction"]

    client -->|"POST /uploads, GET /files/{fileId}"| api
    api --> uploadFn
    api --> statusFn
    uploadFn -. presigned PUT URL .-> client
    client -->|"PUT incoming/#lt;file_id#gt;/#lt;filename#gt;"| bucket
    bucket --> eb --> ingest
    ingest -->|"RECEIVED → QUEUED"| table
    ingest --> queue
    queue -.-> dlq
    queue --> dispatch
    dispatch -->|"PROCESSING + execution_arn"| table
    dispatch --> classify
    transform -->|silver/| bucket
    quarantine -->|"quarantine/ + reason tag"| bucket
    markProcessed --> table
    markQuarantined --> table
    markFailed --> table
    notify --> topic
    sfn -.-> ebFail --> failureFn
    failureFn -->|FAILED| table
    failureFn --> topic
    scheduler --> reportFn
    reportFn -->|"query status-index"| table
    reportFn --> topic
    statusFn --> table
```

**Status lifecycle** (one DynamoDB item per file, key `file_id`):
`RECEIVED → QUEUED → PROCESSING → PROCESSED | QUARANTINED | FAILED`.

**Classification rules**, in order: the extension must be in `AllowedExtensions` (default `csv,json,jsonl,txt`);
size ≤ `MaxFileBytes` (default 10 MiB) and > 0; content must be UTF-8; CSV needs a header and at least one data
row with a consistent column count; JSON must be an object or an array of objects; JSON Lines must have a JSON
object on every non-blank line. Rejection reasons: `extension_not_allowed`, `too_large`, `empty`, `not_utf8`,
`invalid_csv`, `invalid_json`, `invalid_jsonl`.

## AWS features demonstrated

| Feature | Where it lives |
|---|---|
| AWS SAM (infrastructure as code) | `template.yaml`, `samconfig.toml` |
| Lambda — Python 3.12, arm64 | `Globals.Function` in `template.yaml`; handlers in `src/<name>/app.py` |
| S3 event notifications via EventBridge | `IntakeBucket` `NotificationConfiguration.EventBridgeConfiguration`; `IngestFunction` `ObjectCreated` rule (prefix `incoming/`) |
| S3 versioning | `IntakeBucket` `VersioningConfiguration`; object version recorded as `version_id` and used by Classify/Quarantine |
| S3 lifecycle rules | `IntakeBucket` `LifecycleConfiguration`: `incoming-to-glacier-ir-after-30-days`, `silver-to-standard-ia-after-30-days`, `expire-athena-results-after-7-days`, `expire-quarantine-after-90-days`, `expire-noncurrent-versions-after-30-days`, `abort-incomplete-multipart-after-7-days`, `remove-expired-delete-markers` |
| SSE-S3 encryption, public-access block, TLS-only bucket policy | `IntakeBucket` `BucketEncryption` (AES256, bucket key) and `PublicAccessBlockConfiguration`; `IntakeBucketPolicy` `DenyInsecureTransport` |
| SQS with DLQ and partial batch responses | `IntakeQueue` → `IntakeDeadLetterQueue` (`maxReceiveCount` 3); `DispatchFunction` `ReportBatchItemFailures`; `src/dispatch/app.py` |
| Step Functions with Lambda and direct DynamoDB/SNS integrations, retries and catches | `IntakeStateMachine`; `statemachine/intake.asl.json` (`lambda:invoke` tasks with `Retry`/`Catch`, `dynamodb:updateItem` and `sns:publish` service integrations) |
| EventBridge rules — S3 intake and execution failures | `IngestFunction` `ObjectCreated`; `FailureFunction` `ExecutionFailed` (FAILED, TIMED_OUT, ABORTED); both with a retry policy and an SQS dead-letter queue for undeliverable events |
| EventBridge Scheduler — daily report | `ReportFunction` `Daily` (`ScheduleV2`, `cron(0 14 * * ? *)` UTC); `src/report/app.py` |
| SNS alerts, KMS-encrypted | `AlertsTopic` (optional email subscription via `AlertEmail`), encrypted with the customer-managed key `AlertsKey` (rotation on) whose policy lets CloudWatch alarms publish; used by the state machine, `FailureFunction`, `ReportFunction` and all alarms |
| API Gateway REST API with API key and usage-plan throttling | `IntakeApi` (`ApiKeyRequired`, usage plan: rate 10 rps, burst 20, 5,000 requests/month); `UploadUrlFunction`, `StatusFunction` |
| DynamoDB with a GSI and point-in-time recovery | `FilesTable` (on-demand, `status-index` on `status` + `updated_at`, PITR, SSE) |
| CloudWatch dashboard, alarms, logs and X-Ray tracing | `IntakeDashboard` (executions, queue depth and age, dead-letter queue, Lambda errors and duration, API traffic and latency, alarm status; URL in the `DashboardUrl` output); `DeadLetterQueueAlarm`, `IngestErrorsAlarm`, `DispatchErrorsAlarm`, `ExecutionsFailedAlarm`, `QueueAgeAlarm`; JSON logs in per-function log groups with 30-day retention; `Tracing: Active` on functions, tracing on the state machine and API |
| Least-privilege IAM | Per-function inline `Policies` in `template.yaml`: S3 actions scoped to one prefix each (Classify reads only `incoming/*`; Transform writes only `silver/*`; Quarantine writes only `quarantine/*`), DynamoDB actions listed individually (Dispatch may only `UpdateItem`; Report may only `Query` the index), KMS limited to the alerts key. Enforced by `tests/unit/test_template.py` |
| GitHub Actions CI/CD with OIDC deploy | `.github/workflows/ci.yml` (`test` → `sam` → manual `deploy` with `aws-actions/configure-aws-credentials` and a role assumed via OIDC); see [docs/DEPLOY.md](docs/DEPLOY.md) |

## API usage

All requests need the `x-api-key` header. Get the URL and key from the stack outputs
(see [docs/DEPLOY.md](docs/DEPLOY.md#retrieve-the-api-url-and-key)):

```bash
STACK=s3-file-intake-dev
API_URL=$(aws cloudformation describe-stacks --stack-name $STACK \
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)
API_KEY_ID=$(aws cloudformation describe-stacks --stack-name $STACK \
  --query "Stacks[0].Outputs[?OutputKey=='ApiKeyId'].OutputValue" --output text)
API_KEY=$(aws apigateway get-api-key --api-key "$API_KEY_ID" --include-value --query value --output text)
```

**Request an upload URL** — `POST /uploads`

```bash
curl -s -X POST "$API_URL/uploads" \
  -H "x-api-key: $API_KEY" -H "Content-Type: application/json" \
  -d "{\"filename\": \"orders.csv\", \"size\": $(wc -c < orders.csv | tr -d ' ')}"
```

```json
{"file_id": "3f1c…", "key": "incoming/3f1c…/orders.csv", "upload_url": "https://…", "expires_in": 900, "method": "PUT", "size": 52}
```

Responds `201`; `400` if the body or `filename` is missing, the extension is not allowed, or `size` is not
an integer from 1 to `MaxFileBytes`. The URL is signed with SigV4 for the bucket's regional endpoint, and
the declared `size` is part of the signature, so S3 refuses an upload of any other length.

**Upload the file** to the presigned URL (valid for 900 seconds):

```bash
curl -s --upload-file orders.csv "$UPLOAD_URL"
```

**Check status** — `GET /files/{fileId}`

```bash
curl -s -H "x-api-key: $API_KEY" "$API_URL/files/$FILE_ID"
```

```json
{"file_id": "3f1c…", "status": "PROCESSED", "filename": "orders.csv", "size": 52, "format": "csv",
 "records": 2, "output_key": "silver/_other/dt=2026-12-11/3f1c….jsonl",
 "received_at": "…", "updated_at": "…"}
```

Quarantined files return `quarantine_key` and `reason`; failed ones return `error`. Responds `404`
`{"error": "not_found"}` for an unknown id and `400` for an id that is not a UUID.

## Testing

Five levels, defined in [CONTRACT.md](CONTRACT.md#testing-requirements):

1. **Static checks** (CI, every push) — `ruff check src tests`, `cfn-lint template.yaml`, `sam validate --lint`,
   `sam build`, and `tests/unit/test_template.py`, which asserts handlers exist, ASL substitutions match,
   bucket hardening and all seven lifecycle rules, the DLQ, API key and usage plan, no wildcard IAM resources
   (except Step Functions log delivery) and S3 permissions scoped to prefixes.
2. **Unit tests** (CI) — one `tests/unit/test_<name>.py` per function against moto-mocked AWS; the suite is
   gated at 85 % branch-aware coverage.
3. **In-process pipeline test** (CI) — `tests/integration/test_pipeline.py` drives the handlers in order
   (upload → ingest → queue → dispatch → classify → transform or quarantine) against moto for a valid CSV
   and an invalid file.
4. **Deployed smoke test** — `scripts/smoke_test.sh <stack-name>` uploads a valid and an invalid CSV through
   the real API, waits for `PROCESSED` and `QUARANTINED`, checks the output object and the quarantine
   tag, and confirms S3 refuses an upload whose length differs from the signed size; plus a short manual checklist in [docs/DEPLOY.md](docs/DEPLOY.md#manual-checklist).
5. **Independent review** — a fresh reviewer reruns levels 1–3 from a clean checkout and confirms every
   feature claimed in this README exists in the template or code.

## Local development

Requires Python 3.12 and, for `validate`/`build`/`deploy`, the AWS SAM CLI.

```bash
make install    # pip install -r requirements-dev.txt
make lint       # ruff + cfn-lint
make test       # pytest with the 85 % coverage gate
make validate   # sam validate --lint
make build      # sam build
make deploy     # sam deploy; passes AlertEmail from $ALERT_EMAIL if set (first deploy: sam deploy --guided)
make smoke      # scripts/smoke_test.sh $(STACK)
make logs       # sam logs --stack-name $(STACK) --tail
make destroy    # empty the versioned bucket, then sam delete
```

`STACK` defaults to `s3-file-intake-dev`; override with `make smoke STACK=my-stack`.

## Project layout

```
.
├── .github/workflows/ci.yml   # CI: lint, tests, sam validate/build; manual OIDC deploy + smoke test
├── CONTRACT.md                # design contract and testing requirements
├── Makefile
├── README.md
├── docs/DEPLOY.md             # deployment, CI setup, cost notes, teardown
├── pyproject.toml             # pytest, coverage and ruff settings
├── requirements-dev.txt
├── samconfig.toml
├── scripts/smoke_test.sh      # deployed smoke test
├── src/
│   ├── requirements.txt       # Lambda runtime dependencies
│   ├── common/                # aws clients, config, S3 keys, DynamoDB records, HTTP responses
│   ├── ingest/  dispatch/  classify/  transform/  quarantine/
│   └── upload_url/  status/  report/  failure/
├── statemachine/intake.asl.json
├── template.yaml
└── tests/
    ├── conftest.py            # moto fixtures
    ├── unit/                  # test_template.py, test_common.py, test_<function>.py
    └── integration/test_pipeline.py
```

## Deployment

See [docs/DEPLOY.md](docs/DEPLOY.md) for prerequisites, the first guided deploy, a manual walkthrough, the
smoke test, GitHub OIDC setup for CI deploys, cost notes and teardown.

## Round two: analytics

Synthea synthetic patients (`generator/`) flow through the same pipeline into `silver/<table>/dt=…/`, which Glue
exposes as tables (partition projection). dbt-athena (`analytics/`) builds deduplicated staging views and gold
Parquet tables (`claims_by_payer_month`, `encounters_monthly`, `top_conditions`); `bi_report/` renders them,
with pipeline quality from DynamoDB, into a static HTML report. See `docs/ROUND2_PLAN.md` and `docs/DEPLOY.md`.
