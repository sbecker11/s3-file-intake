#!/usr/bin/env bash
# Deployed smoke test for s3-file-intake (CONTRACT.md "Level 4 — deployed smoke test").
#
# Usage: scripts/smoke_test.sh <stack-name>
#
# Uploads one valid CSV and one invalid CSV through the API's presigned URLs, waits for
# them to reach PROCESSED and QUARANTINED, and checks the resulting S3 objects.
# Region: AWS_REGION, then AWS_DEFAULT_REGION, then us-west-2.
# Requires: aws CLI v2 (with credentials), curl, jq.
set -euo pipefail

STACK="${1:-}"
if [[ -z "$STACK" ]]; then
  echo "usage: $0 <stack-name>" >&2
  exit 2
fi
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-west-2}}"
POLL_INTERVAL=5
POLL_TIMEOUT=120

FAILURES=0
pass() { echo "PASS  $*"; }
fail() { echo "FAIL  $*"; FAILURES=$((FAILURES + 1)); }
die() { fail "$*"; echo "Smoke test aborted: $FAILURES failure(s)."; exit 1; }

# ------------------------------------------------------------------ prerequisites
for tool in aws curl jq; do
  if command -v "$tool" >/dev/null 2>&1; then
    pass "found $tool"
  else
    die "required tool '$tool' not found on PATH"
  fi
done

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

# ------------------------------------------------------------------ stack outputs
if ! OUTPUTS="$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
      --query 'Stacks[0].Outputs' --output json)"; then
  die "describe-stacks $STACK in $REGION"
fi
output() { jq -r --arg k "$1" '.[] | select(.OutputKey == $k) | .OutputValue' <<<"$OUTPUTS"; }
BUCKET="$(output BucketName)"
API_URL="$(output ApiUrl)"
API_KEY_ID="$(output ApiKeyId)"
if [[ -n "$BUCKET" && -n "$API_URL" && -n "$API_KEY_ID" ]]; then
  pass "stack outputs: BucketName=$BUCKET ApiUrl=$API_URL"
else
  die "stack $STACK is missing BucketName, ApiUrl or ApiKeyId outputs"
fi
API_URL="${API_URL%/}"

if API_KEY="$(aws apigateway get-api-key --api-key "$API_KEY_ID" --include-value \
      --region "$REGION" --query value --output text)" && [[ -n "$API_KEY" && "$API_KEY" != "None" ]]; then
  pass "read API key value"
else
  die "aws apigateway get-api-key --api-key $API_KEY_ID --include-value"
fi

# ------------------------------------------------------------------ test files
VALID_FILE="$WORKDIR/smoke-valid.csv"
INVALID_FILE="$WORKDIR/smoke-invalid.csv"
printf 'id,name,amount\n1,alpha,10.5\n2,beta,20\n' >"$VALID_FILE"
printf 'id,name,amount\n' >"$INVALID_FILE"   # header only, no data rows -> invalid_csv

# file_size <path> -> byte count (portable: macOS and Linux)
file_size() {
  wc -c <"$1" | tr -d ' '
}

# request_upload <filename> <size> -> prints the JSON response body; non-zero unless HTTP 201
request_upload() {
  local body="$WORKDIR/upload-$1.json" code
  code="$(curl -sS -o "$body" -w '%{http_code}' -X POST "$API_URL/uploads" \
    -H "x-api-key: $API_KEY" -H 'Content-Type: application/json' \
    --data "$(jq -cn --arg f "$1" --argjson s "$2" '{filename: $f, size: $s}')")" || return 1
  if [[ "$code" != "201" ]]; then
    echo "HTTP $code: $(cat "$body")" >&2
    return 1
  fi
  cat "$body"
}

# put_file <presigned-url> <local-file>; non-zero unless HTTP 200
put_file() {
  local code
  code="$(curl -sS -o "$WORKDIR/put.out" -w '%{http_code}' --upload-file "$2" "$1")" || return 1
  if [[ "$code" != "200" ]]; then
    echo "HTTP $code: $(cat "$WORKDIR/put.out")" >&2
    return 1
  fi
}

# wait_for_status <file_id> <expected-status>; prints the final status JSON; non-zero on timeout
wait_for_status() {
  local file_id="$1" expected="$2" elapsed=0 body status=""
  while (( elapsed <= POLL_TIMEOUT )); do
    body="$(curl -sS -H "x-api-key: $API_KEY" "$API_URL/files/$file_id" || true)"
    status="$(jq -r '.status // empty' <<<"$body" 2>/dev/null || true)"
    if [[ "$status" == "$expected" ]]; then
      echo "$body"
      return 0
    fi
    if [[ "$status" == "FAILED" || ( "$status" =~ ^(PROCESSED|QUARANTINED)$ && "$status" != "$expected" ) ]]; then
      echo "reached $status instead of $expected: $body" >&2
      return 1
    fi
    sleep "$POLL_INTERVAL"
    elapsed=$((elapsed + POLL_INTERVAL))
  done
  echo "timed out after ${POLL_TIMEOUT}s; last status '${status:-none}': $body" >&2
  return 1
}

# ------------------------------------------------------------------ uploads
# Plain variables, not an associative array: macOS ships bash 3.2, which has no `declare -A`.
VALID_ID=""
INVALID_ID=""
for name in smoke-valid.csv smoke-invalid.csv; do
  if resp="$(request_upload "$name" "$(file_size "$WORKDIR/$name")")"; then
    file_id="$(jq -r '.file_id' <<<"$resp")"
    upload_url="$(jq -r '.upload_url' <<<"$resp")"
    pass "POST /uploads $name -> file_id $file_id"
  else
    fail "POST /uploads $name"
    continue
  fi
  if put_file "$upload_url" "$WORKDIR/$name"; then
    pass "PUT $name to presigned URL"
    if [[ "$name" == smoke-valid.csv ]]; then VALID_ID="$file_id"; else INVALID_ID="$file_id"; fi
  else
    fail "PUT $name to presigned URL"
  fi
done

# ------------------------------------------------------------------ signed size is enforced
# Ask for a 5-byte upload, then send the larger valid file: S3 must refuse it.
if resp="$(request_upload smoke-size.csv 5)"; then
  size_url="$(jq -r '.upload_url' <<<"$resp")"
  size_code="$(curl -sS -o "$WORKDIR/size.out" -w '%{http_code}' --upload-file "$VALID_FILE" "$size_url" || true)"
  if [[ "$size_code" =~ ^[0-9]+$ && "$size_code" != "200" ]]; then
    pass "PUT with a size other than the signed size is refused (HTTP $size_code)"
  else
    fail "PUT with a size other than the signed size was accepted (HTTP ${size_code:-none})"
  fi
else
  fail "POST /uploads smoke-size.csv"
fi

# ------------------------------------------------------------------ valid file -> PROCESSED
if [[ -n "$VALID_ID" ]]; then
  fid="$VALID_ID"
  if result="$(wait_for_status "$fid" PROCESSED)"; then
    pass "GET /files/$fid -> PROCESSED (records=$(jq -r '.records // "?"' <<<"$result"))"
    output_key="$(jq -r '.output_key // empty' <<<"$result")"
    if [[ -n "$output_key" ]] && aws s3api head-object --bucket "$BUCKET" --key "$output_key" \
        --region "$REGION" >/dev/null; then
      pass "processed object exists: s3://$BUCKET/$output_key"
    else
      fail "processed object s3://$BUCKET/${output_key:-<missing output_key>}"
    fi
  else
    fail "GET /files/$fid did not reach PROCESSED"
  fi
fi

# ------------------------------------------------------------------ invalid file -> QUARANTINED
if [[ -n "$INVALID_ID" ]]; then
  fid="$INVALID_ID"
  if result="$(wait_for_status "$fid" QUARANTINED)"; then
    pass "GET /files/$fid -> QUARANTINED (reason=$(jq -r '.reason // "?"' <<<"$result"))"
    quarantine_key="$(jq -r '.quarantine_key // empty' <<<"$result")"
    if [[ -n "$quarantine_key" ]] && tags="$(aws s3api get-object-tagging --bucket "$BUCKET" \
        --key "$quarantine_key" --region "$REGION" --output json)" \
        && jq -e '.TagSet[] | select(.Key == "reason")' <<<"$tags" >/dev/null; then
      pass "quarantine copy tagged: s3://$BUCKET/$quarantine_key reason=$(jq -r '.TagSet[] | select(.Key == "reason") | .Value' <<<"$tags")"
    else
      fail "quarantine copy s3://$BUCKET/${quarantine_key:-<missing quarantine_key>} with a 'reason' tag"
    fi
  else
    fail "GET /files/$fid did not reach QUARANTINED"
  fi
fi

# ------------------------------------------------------------------ summary
if (( FAILURES > 0 )); then
  echo "Smoke test FAILED: $FAILURES failure(s)."
  exit 1
fi
echo "Smoke test PASSED."
