#!/usr/bin/env bash
# Generate synthetic patients with a pinned Synthea release and upload them through the intake API.
#
# Usage: generator/run.sh [stack-name]            (default s3-file-intake-dev)
# Env:   SEED (42) POPULATION (100) STATE (Utah) FAULT_RATE (0.10) REFERENCE_DATE (today, YYYYMMDD)
#        AWS_REGION (us-west-2) KEEP_OUTPUT=1 to keep the Synthea output directory, VERIFY=0 to skip verify
# Needs: java 17+, python with requirements-dev.txt, aws CLI v2 with credentials, curl, jq.
set -euo pipefail

SYNTHEA_VERSION="v4.0.0"
SYNTHEA_SHA256="ed43c20ad40ba5c3bc724503a5af032715fe3c491620b766148e7c2361e6ecc1"
SYNTHEA_URL="https://github.com/synthetichealth/synthea/releases/download/${SYNTHEA_VERSION}/synthea-with-dependencies.jar"

STACK="${1:-s3-file-intake-dev}"
REGION="${AWS_REGION:-us-west-2}"
SEED="${SEED:-42}"
POPULATION="${POPULATION:-100}"
STATE="${STATE:-Utah}"
FAULT_RATE="${FAULT_RATE:-0.10}"
REFERENCE_DATE="${REFERENCE_DATE:-$(date +%Y%m%d)}"
RUN_ID="${RUN_ID:-${REFERENCE_DATE}-s${SEED}}"

REPO="$(cd "$(dirname "$0")/.." && pwd)"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/s3-file-intake"
JAR="$CACHE/synthea-${SYNTHEA_VERSION}.jar"
RUNS="$REPO/generator/runs"
OUT="$RUNS/$RUN_ID/synthea"
PYTHON="${PYTHON:-$REPO/.venv/bin/python}"
[[ -x "$PYTHON" ]] || PYTHON=python3

sha256() {
  if command -v shasum >/dev/null; then shasum -a 256 "$1" | cut -d' ' -f1; else sha256sum "$1" | cut -d' ' -f1; fi
}

mkdir -p "$CACHE" "$RUNS/$RUN_ID"
if [[ ! -f "$JAR" ]] || [[ "$(sha256 "$JAR")" != "$SYNTHEA_SHA256" ]]; then
  echo "Downloading Synthea $SYNTHEA_VERSION"
  curl -fsSL -o "$JAR.tmp" "$SYNTHEA_URL"
  got="$(sha256 "$JAR.tmp")"
  if [[ "$got" != "$SYNTHEA_SHA256" ]]; then
    echo "Checksum mismatch for $SYNTHEA_URL: got $got" >&2
    rm -f "$JAR.tmp"; exit 1
  fi
  mv "$JAR.tmp" "$JAR"
fi

echo "Synthea: seed=$SEED population=$POPULATION state=$STATE reference=$REFERENCE_DATE run=$RUN_ID"
rm -rf "$OUT"
java -jar "$JAR" -s "$SEED" -cs "$SEED" -r "$REFERENCE_DATE" -p "$POPULATION" \
  --exporter.baseDirectory="$OUT" \
  --exporter.csv.export=true \
  --exporter.fhir.export=true \
  --exporter.hospital.fhir.export=true \
  --exporter.practitioner.fhir.export=true \
  "$STATE"

OUTPUTS="$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
  --query 'Stacks[0].Outputs' --output json)"
output() { jq -r --arg k "$1" '.[] | select(.OutputKey == $k) | .OutputValue' <<<"$OUTPUTS"; }
API_URL="$(output ApiUrl)"
MAX_BYTES="$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
  --query "Stacks[0].Parameters[?ParameterKey=='MaxFileBytes'].ParameterValue" --output text)"
[[ "$MAX_BYTES" =~ ^[0-9]+$ ]] || MAX_BYTES=10485760
INTAKE_API_KEY="$(aws apigateway get-api-key --api-key "$(output ApiKeyId)" --include-value \
  --region "$REGION" --query value --output text)"
export INTAKE_API_KEY

cd "$REPO"
status=0
"$PYTHON" -m generator.upload --out-dir "$OUT" --api-url "$API_URL" --run-id "$RUN_ID" \
  --fault-rate "$FAULT_RATE" --seed "$SEED" --max-bytes "$MAX_BYTES" --manifest "$RUNS/$RUN_ID/manifest.json" || status=$?

if [[ "$status" == 0 && "${VERIFY:-1}" == 1 ]]; then
  echo "Verifying pipeline outcomes (up to 10 minutes)"
  "$PYTHON" -m generator.verify --manifest "$RUNS/$RUN_ID/manifest.json" --api-url "$API_URL" || status=$?
fi

[[ "${KEEP_OUTPUT:-0}" == 1 ]] || rm -rf "$OUT"
echo "Manifest: $RUNS/$RUN_ID/manifest.json"
exit "$status"
