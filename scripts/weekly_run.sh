#!/usr/bin/env bash
# Weekly analytics run on mini1, started by launchd (see ops/launchd/ and make install-schedule):
#   make generate -> make dbt-build -> make report -> scripts/publish_report.sh
# Skips if the last successful run was under MIN_DAYS (6) days ago, so RunAtLoad at login does not
# repeat the week's run; FORCE=1 runs anyway. On failure, publishes to the stack's alerts SNS topic.
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
STACK="${STACK:-s3-file-intake-dev}"
REGION="${AWS_REGION:-us-west-2}"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/s3-file-intake"
STAMP="$STATE_DIR/last_success"
MIN_DAYS="${MIN_DAYS:-6}"
mkdir -p "$STATE_DIR"

if [[ "${FORCE:-0}" != 1 && -f "$STAMP" ]]; then
  age_days=$(( ($(date +%s) - $(cat "$STAMP")) / 86400 ))
  if (( age_days < MIN_DAYS )); then
    echo "$(date '+%F %T') last success ${age_days} day(s) ago; skipping"
    exit 0
  fi
fi

cd "$REPO" || exit 1
# shellcheck disable=SC1091
[[ -f .venv/bin/activate ]] && source .venv/bin/activate

alert() {
  local msg="s3-file-intake weekly run failed at: $1 (log: ~/Library/Logs/s3-file-intake/weekly.log)"
  echo "$msg" >&2
  local topic
  topic="$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='AlertsTopicArn'].OutputValue" --output text 2>/dev/null)" || true
  if [[ -n "${topic:-}" && "$topic" != "None" ]]; then
    aws sns publish --topic-arn "$topic" --region "$REGION" \
      --subject "s3-file-intake weekly run failed" --message "$msg" >/dev/null 2>&1 || true
  fi
  exit 1
}

# After wake the network and credentials can take a moment; wait up to 2 minutes.
for _ in $(seq 1 12); do
  aws sts get-caller-identity --region "$REGION" >/dev/null 2>&1 && break
  sleep 10
done
aws sts get-caller-identity --region "$REGION" >/dev/null 2>&1 || alert "AWS credentials (aws sts get-caller-identity)"

run() { echo "== $(date '+%F %T') $*"; "$@"; }
run make generate STACK="$STACK" REGION="$REGION" || alert "make generate"
run make dbt-build STACK="$STACK" REGION="$REGION" || alert "make dbt-build"
run make report STACK="$STACK" REGION="$REGION" || alert "make report"
run bash scripts/publish_report.sh || alert "publish_report.sh"

date +%s > "$STAMP"
echo "== $(date '+%F %T') weekly run complete"
