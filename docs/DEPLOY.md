# Deploying s3-file-intake

This guide covers a first deploy from your machine, a manual walkthrough, the smoke test, CI deploys through
GitHub OIDC, cost notes and teardown. Resource, parameter and output names below match `template.yaml`.

## Prerequisites

- An AWS account you can create IAM roles, Lambda functions, S3 buckets and the other resources in.
- AWS CLI v2, configured with credentials (`aws configure` or `aws sso login`); `aws sts get-caller-identity` should work.
- AWS SAM CLI (`sam --version`).
- Python 3.12 (the Lambda runtime; `sam build` uses it).
- `jq` and `curl` (used by the smoke test and the examples below).

The defaults in `samconfig.toml` are stack `s3-file-intake-dev`, region `us-west-2`, `CAPABILITY_IAM`,
`Stage=dev`, and a SAM-managed artifact bucket (`resolve_s3 = true`).

## First deploy

```bash
make install            # dev dependencies (optional for deploying, needed for make test / make destroy)
sam build
sam deploy --guided
```

Answers for `--guided`:

| Prompt | Value |
|---|---|
| Stack Name | `s3-file-intake-dev` — the Makefile and smoke test use this name; if you choose another, pass `STACK=<name>` to `make` |
| AWS Region | `us-west-2` (or your region; then also pass `REGION=<region>` to `make`) |
| Parameter `Stage` | `dev` (allowed: `dev`, `prod`; used as the API stage name) |
| Parameter `AlertEmail` | your email address for alerts, or blank for none |
| Parameter `MaxFileBytes` | `10485760` (10 MiB) unless you want another limit |
| Parameter `AllowedExtensions` | `csv,json,jsonl,txt` |
| Allow SAM CLI IAM role creation | `Y` |
| Functions without authorization prompts (if shown) | `y` — the API is protected by an API key and usage plan rather than an authorizer |
| Save arguments to configuration file | Your choice. Saving writes `AlertEmail` into `samconfig.toml`; if you don't want your address committed, save to `samconfig-local.toml` (git-ignored) and deploy with `sam deploy --config-file samconfig-local.toml` |

If you set `AlertEmail`, AWS SNS sends a "Subscription Confirmation" email. **Click the confirm link**, or no
alerts will be delivered.

Later deploys: `make deploy` (runs `sam build` then `sam deploy`). Parameters you don't override keep their
previous values on an existing stack. To set or change the alert address without committing it, export it in
your shell profile and `make deploy` passes it along:

```bash
echo 'export ALERT_EMAIL=you@example.com' >> ~/.zshrc   # then open a new terminal
make deploy
```

## Retrieve the API URL and key

The stack outputs are `BucketName`, `ApiUrl`, `ApiKeyId`, `TableName`, `StateMachineArn`, `QueueUrl`,
`DeadLetterQueueUrl` and `AlertsTopicArn`.

```bash
STACK=s3-file-intake-dev
out() { aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
BUCKET=$(out BucketName)
API_URL=$(out ApiUrl)
API_KEY=$(aws apigateway get-api-key --api-key "$(out ApiKeyId)" --include-value --query value --output text)
```

## Manual walkthrough

**1. Presigned upload.**

```bash
printf 'id,name\n1,alpha\n2,beta\n' > sample.csv
RESP=$(curl -s -X POST "$API_URL/uploads" -H "x-api-key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"filename\": \"sample.csv\", \"size\": $(wc -c < sample.csv | tr -d ' ')}")
echo "$RESP"            # {"file_id": ..., "key": "incoming/<file_id>/sample.csv", "upload_url": ..., "expires_in": 900, "method": "PUT", "size": 23}
FILE_ID=$(jq -r .file_id <<<"$RESP")
curl -s --upload-file sample.csv "$(jq -r .upload_url <<<"$RESP")"
```

**2. Status check.** Within a few seconds the status moves `RECEIVED → QUEUED → PROCESSING → PROCESSED`:

```bash
curl -s -H "x-api-key: $API_KEY" "$API_URL/files/$FILE_ID" | jq
aws s3 ls "s3://$BUCKET/silver/_other/" --recursive | grep "$FILE_ID"   # dt=<today>/<file_id>.jsonl
```

**3. Direct upload** (no API). Use a lowercase UUID as the folder so the file keeps that id:

```bash
FILE_ID=$(python3 -c 'import uuid; print(uuid.uuid4())')
aws s3 cp sample.csv "s3://$BUCKET/incoming/$FILE_ID/sample.csv"
curl -s -H "x-api-key: $API_KEY" "$API_URL/files/$FILE_ID" | jq
```

An object uploaded somewhere else under `incoming/` (for example `incoming/sample.csv`) is still processed but
gets a newly generated `file_id`; find it in the `FilesTable` DynamoDB table (output `TableName`).

**4. An invalid file.** Upload a CSV with only a header row the same way; it ends `QUARANTINED` with
`reason` `invalid_csv`, a copy appears under `quarantine/<file_id>/` tagged with `reason` and `file-id`, and
an SNS message with subject `s3-file-intake: file quarantined` is published.

## Smoke test

```bash
make smoke                       # = bash scripts/smoke_test.sh s3-file-intake-dev
make smoke STACK=my-stack REGION=us-east-1
```

The script reads the stack outputs and API key, requests two upload URLs, PUTs `smoke-valid.csv` (header + 2
rows) and `smoke-invalid.csv` (header only), polls `GET /files/{fileId}` every 5 s for up to 120 s until they
reach `PROCESSED` and `QUARANTINED`, then checks the processed object exists and the quarantine copy has a
`reason` tag. It prints `PASS`/`FAIL` per step and exits non-zero on any failure. It needs AWS CLI v2, `curl`
and `jq`, and credentials allowed to describe the stack, read the API key, and read objects and tags in the
bucket.

## Manual checklist

After `make smoke` passes, confirm:

- [ ] **SNS email for the quarantined file** — with a confirmed `AlertEmail` subscription, an email with subject
      `s3-file-intake: file quarantined` arrived for `smoke-invalid.csv` (reason `invalid_csv`).
- [ ] **The five alarms exist** — `DeadLetterQueueAlarm`, `IngestErrorsAlarm`, `DispatchErrorsAlarm`,
      `ExecutionsFailedAlarm` and `QueueAgeAlarm` (CloudFormation names them `<stack>-<LogicalId>-<suffix>`):
      ```bash
      aws cloudwatch describe-alarms --alarm-name-prefix "$STACK-" --query 'MetricAlarms[].AlarmName'
      ```
- [ ] **The dashboard shows data** — open the `DashboardUrl` output; after the smoke test the execution,
      queue and Lambda widgets have points.
- [ ] **An alarm can reach your email** — confirms the KMS key policy lets CloudWatch publish:
      ```bash
      aws cloudwatch set-alarm-state --alarm-name "$(aws cloudwatch describe-alarms --alarm-name-prefix "$STACK-QueueAgeAlarm" \
        --query 'MetricAlarms[0].AlarmName' --output text)" --state-value ALARM --state-reason "manual test"
      ```
- [ ] **The six lifecycle rules are on the bucket** — `expire-incoming-after-7-days`,
      `processed-to-standard-ia-after-30-days`, `expire-quarantine-after-90-days`,
      `expire-noncurrent-versions-after-30-days`, `abort-incomplete-multipart-after-7-days`,
      `remove-expired-delete-markers`:
      ```bash
      aws s3api get-bucket-lifecycle-configuration --bucket "$BUCKET" --query 'Rules[].ID'
      ```
- [ ] **Versioning is enabled**:
      ```bash
      aws s3api get-bucket-versioning --bucket "$BUCKET"     # "Status": "Enabled"
      ```

## CI deploys with GitHub OIDC

`.github/workflows/ci.yml` runs `test` and `sam` on every push and pull request to `main`. The `deploy` job runs
only when you start the workflow manually (**Actions → ci → Run workflow**) with **deploy** checked. It uses the
GitHub environment `aws-dev`, assumes an IAM role through OIDC (no long-lived keys), runs `sam build`,
`sam deploy --no-confirm-changeset --no-fail-on-empty-changeset`, then `scripts/smoke_test.sh s3-file-intake-dev`.

**1. Create the GitHub OIDC identity provider** in IAM (once per account):

```bash
aws iam create-open-id-connect-provider \
  --url https://token.actions.githubusercontent.com \
  --client-id-list sts.amazonaws.com
```

(Older CLI versions also require `--thumbprint-list`; AWS no longer uses it for this provider.)

**2. Create the deploy role** with this trust policy, restricted to the repository `sbecker11/s3-file-intake`
and the `aws-dev` environment (replace `<ACCOUNT_ID>`):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {"Federated": "arn:aws:iam::<ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com"},
      "Action": "sts:AssumeRoleWithWebIdentity",
      "Condition": {
        "StringEquals": {
          "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
          "token.actions.githubusercontent.com:sub": "repo:sbecker11/s3-file-intake:environment:aws-dev"
        }
      }
    }
  ]
}
```

**3. Give the role deploy permissions.** It needs to run CloudFormation with change sets and create or update
every resource type in the template — IAM roles (including `iam:PassRole`), Lambda, S3 (the intake bucket and
the SAM-managed artifact bucket), SQS, SNS, DynamoDB, Step Functions, EventBridge rules, EventBridge Scheduler,
API Gateway, CloudWatch Logs and alarms — plus what the smoke test uses (`cloudformation:DescribeStacks`,
`apigateway:GET` on the API key, `s3:GetObject` and `s3:GetObjectTagging` on the intake bucket). Starting broad
and tightening is common; scope down where you can, for example by limiting CloudFormation to stacks named
`s3-file-intake-*` and `aws-sam-cli-managed-default`, limiting IAM actions to roles whose names start with
`s3-file-intake-`, and adding a permissions boundary to the deploy role.

**4. Configure GitHub.** In the repository settings create the environment `aws-dev` (optionally with required
reviewers) and add the secret `AWS_DEPLOY_ROLE_ARN` with the role's ARN.

The CI deploy uses `samconfig.toml` (stack `s3-file-intake-dev`, region `us-west-2`). Do the first deploy from
your machine so `AlertEmail` and the other parameters are set; later CI deploys keep the existing values.

## Cost notes

- Nearly everything is pay-per-request: Lambda, API Gateway, SQS, SNS, Step Functions (standard workflows,
  billed per state transition), EventBridge, DynamoDB on-demand and S3 requests. At low, test-level volume the
  bill is expected to be cents per month.
- Fixed monthly charges: the customer-managed KMS key for the alerts topic (about $1/month, needed so
  CloudWatch alarms can publish to an encrypted topic), the five CloudWatch alarms and the dashboard (each a
  small monthly charge; the free tier covers a few alarms and dashboards). X-Ray traces, CloudWatch Logs
  storage (30-day retention) and DynamoDB point-in-time recovery are billed by volume.
- S3 versioning keeps overwritten and deleted object versions for 30 days
  (`expire-noncurrent-versions-after-30-days`), so storage drops only after that window.
- Check the current AWS pricing pages for your region before relying on these estimates.

## Teardown

```bash
make destroy                     # or: make destroy STACK=my-stack REGION=us-east-1
```

CloudFormation cannot delete a bucket that still contains objects, and in a versioned bucket deleting the
current objects only adds delete markers — the old versions remain. `make destroy` therefore reads the
`BucketName` output, deletes **every object version and delete marker** in it (via boto3, installed by
`make install`), and then runs `sam delete --stack-name <stack> --no-prompts`. This permanently deletes all
uploaded, processed and quarantined files.

`sam delete` leaves the SAM-managed artifact bucket (stack `aws-sam-cli-managed-default`), which other SAM
projects in the account and region may share; delete it separately only if nothing else uses it.

## Round two: silver layer, Glue and Athena

After deploying the `round2-generator` branch:

```bash
make generate                                   # new run; files now land in silver/<table>/dt=<today>/
python scripts/check_silver_schema.py "$BUCKET" # compare real column names with schemas/silver_tables.json
# if anything differs:
python scripts/check_silver_schema.py "$BUCKET" --write && python scripts/gen_glue_tables.py && make deploy
```

Then try a query (database `s3_file_intake_dev`, workgroup `s3-file-intake-dev-analytics`):

```bash
aws athena start-query-execution --work-group s3-file-intake-dev-analytics \
  --query-string "SELECT gender, count(*) FROM s3_file_intake_dev.patients GROUP BY 1" --region us-west-2
aws athena get-query-results --query-execution-id <id> --region us-west-2
```
Round-one objects under `processed/` are not moved; they stay until you delete them.

## Round two: gold layer and report

```bash
make install                 # adds dbt-core + dbt-athena-community
make dbt-build               # staging views + gold Parquet tables in s3://<bucket>/gold/, then dbt tests + freshness
make report                  # site/index.html and site/data.json; open site/index.html
```
`dbt build` must pass with no errors (warnings on `accepted_values` are allowed). If a staging model fails on a
missing column, run `scripts/check_silver_schema.py` first: the silver column names may differ from the schema.

## Weekly run and GitHub Pages (mini1)

One time, after the branch is merged and pushed:
```bash
make report && make publish        # creates the gh-pages branch with index.html and data.json
gh api -X POST repos/sbecker11/s3-file-intake/pages -f "source[branch]=gh-pages" -f "source[path]=/"
# report: https://sbecker11.github.io/s3-file-intake/
make install-schedule              # launchd job: daily 03:17 heartbeat; full run when the last success is 6+ days old
```
`make install-schedule` loads the job immediately; with no earlier success recorded, the first run starts right
away (about 5 minutes). Watch it with `tail -f ~/Library/Logs/s3-file-intake/weekly.log`. `make weekly FORCE=1`
runs it by hand; `make uninstall-schedule` removes it. A failed step publishes to the alerts SNS topic.

The job needs AWS credentials that work without a prompt (an access-key profile, or an SSO session that is still
valid). If they fail, the SNS alert cannot be sent either, so the job also shows a macOS notification, and the
stack's `WeeklyRunMissingAlarm` (a dead-man check on the daily `LastSuccessAgeDays` heartbeat) emails you after
two days without a heartbeat or when the last success is more than 8 days old. That alarm also fires if mini1 is
off or asleep for two days, and it is in ALARM from the deploy until the job's first heartbeat, so install the
schedule right after deploying.

Custom metrics (`S3FileIntake` namespace: `FilesByOutcome`, `RecordsWritten` by table, `FilesQuarantined` by
reason) appear on the stack's dashboard after the next deploy and upload.

### After the review fixes (December 2026)
- Gold tables move from `athena-results/tables/…` to `s3://<bucket>/gold/<table>/` on the next `make dbt-build`.
- Silver rows written before this deploy have no `run_id`, so gold reads only runs uploaded afterwards: run
  `make generate` once after deploying, then `make dbt-build` and `make report`.
- `WeeklyRunMissingAlarm` starts in ALARM until the first heartbeat; `make install-schedule` sends one at once.
