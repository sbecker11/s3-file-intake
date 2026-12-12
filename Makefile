# s3-file-intake developer commands. Run `make help` for a list.
STACK ?= s3-file-intake-dev
REGION ?= us-west-2
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.DEFAULT_GOAL := help
.PHONY: help install lint test validate build deploy smoke generate verify dbt-build report publish weekly install-schedule uninstall-schedule logs destroy

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

install: ## Install development dependencies
	$(PYTHON) -m pip install -r requirements-dev.txt -r analytics/requirements.txt

lint: ## Ruff and cfn-lint
	ruff check src tests generator scripts bi_report
	ruff format --check src tests generator scripts bi_report
	@if command -v shellcheck >/dev/null; then shellcheck scripts/*.sh generator/run.sh; else echo "shellcheck not installed; skipped"; fi
	cfn-lint template.yaml

test: ## Unit tests with the 85% branch-coverage gate
	$(PYTHON) -m pytest --cov=src --cov=generator --cov=bi_report --cov-branch --cov-report=term-missing --cov-fail-under=85

validate: ## sam validate --lint
	sam validate --lint --region $(REGION)

build: ## sam build
	sam build --region $(REGION)

deploy: build ## sam deploy; set ALERT_EMAIL to (re)set the alert address (first time: `sam deploy --guided`)
	sam deploy --stack-name $(STACK) --region $(REGION) --no-fail-on-empty-changeset \
	  $(if $(ALERT_EMAIL),--parameter-overrides AlertEmail=$(ALERT_EMAIL))

smoke: ## Deployed smoke test against $(STACK)
	AWS_REGION=$(REGION) bash scripts/smoke_test.sh $(STACK)

generate: ## Synthea run uploaded through $(STACK) (see generator/README.md)
	AWS_REGION=$(REGION) bash generator/run.sh $(STACK)

verify: ## Check a run's pipeline outcomes: make verify RUN_ID=<run_id>
	@test -n "$(RUN_ID)" || { echo "usage: make verify RUN_ID=<run_id>"; exit 2; }
	@OUT=$$(aws cloudformation describe-stacks --stack-name $(STACK) --region $(REGION) --query 'Stacks[0].Outputs' --output json); \
	API_URL=$$(echo "$$OUT" | jq -r '.[] | select(.OutputKey=="ApiUrl") | .OutputValue'); \
	KEY_ID=$$(echo "$$OUT" | jq -r '.[] | select(.OutputKey=="ApiKeyId") | .OutputValue'); \
	INTAKE_API_KEY=$$(aws apigateway get-api-key --api-key "$$KEY_ID" --include-value --region $(REGION) --query value --output text) \
	$(PYTHON) -m generator.verify --manifest generator/runs/$(RUN_ID)/manifest.json --api-url "$$API_URL"

DBT_ENV = DBT_BUCKET=$$(aws cloudformation describe-stacks --stack-name $(STACK) --region $(REGION) \
	  --query "Stacks[0].Outputs[?OutputKey=='BucketName'].OutputValue" --output text) \
	  DBT_GLUE_DATABASE=$$(aws cloudformation describe-stacks --stack-name $(STACK) --region $(REGION) \
	  --query "Stacks[0].Outputs[?OutputKey=='GlueDatabaseName'].OutputValue" --output text) \
	  DBT_ATHENA_WORKGROUP=$$(aws cloudformation describe-stacks --stack-name $(STACK) --region $(REGION) \
	  --query "Stacks[0].Outputs[?OutputKey=='AthenaWorkGroupName'].OutputValue" --output text) \
	  AWS_REGION=$(REGION)

dbt-build: ## dbt build (gold models + tests) and source freshness against Athena
	$(DBT_ENV) dbt build --project-dir analytics --profiles-dir analytics
	$(DBT_ENV) dbt source freshness --project-dir analytics --profiles-dir analytics

report: ## Static BI report from gold + DynamoDB into site/
	$(PYTHON) -m bi_report --stack $(STACK) --region $(REGION) --out site

publish: ## Publish site/ to the gh-pages branch (GitHub Pages)
	bash scripts/publish_report.sh

weekly: ## Full weekly run now: generate, dbt-build, report, publish (FORCE=1 to ignore the 6-day guard)
	STACK=$(STACK) AWS_REGION=$(REGION) bash scripts/weekly_run.sh

LAUNCHD_LABEL = com.spexture.s3-file-intake.weekly
LAUNCHD_PLIST = $(HOME)/Library/LaunchAgents/$(LAUNCHD_LABEL).plist

install-schedule: ## mini1: install the launchd job (daily 03:17 heartbeat; full run when last success is 6+ days old)
	mkdir -p $(HOME)/Library/LaunchAgents $(HOME)/Library/Logs/s3-file-intake
	sed -e "s|__REPO__|$(CURDIR)|g" -e "s|__HOME__|$(HOME)|g" ops/launchd/$(LAUNCHD_LABEL).plist > $(LAUNCHD_PLIST)
	plutil -lint $(LAUNCHD_PLIST)
	-launchctl bootout gui/$$(id -u)/$(LAUNCHD_LABEL) 2>/dev/null
	launchctl bootstrap gui/$$(id -u) $(LAUNCHD_PLIST)
	@echo "Installed $(LAUNCHD_LABEL); log: ~/Library/Logs/s3-file-intake/weekly.log"

uninstall-schedule: ## mini1: remove the weekly launchd job
	-launchctl bootout gui/$$(id -u)/$(LAUNCHD_LABEL)
	rm -f $(LAUNCHD_PLIST)

logs: ## Tail logs for every function in $(STACK)
	sam logs --stack-name $(STACK) --region $(REGION) --tail

destroy: ## Empty the versioned bucket, then delete $(STACK)
	@BUCKET=$$(aws cloudformation describe-stacks --stack-name $(STACK) --region $(REGION) \
	  --query "Stacks[0].Outputs[?OutputKey=='BucketName'].OutputValue" --output text); \
	if [ -n "$$BUCKET" ] && [ "$$BUCKET" != "None" ]; then \
	  echo "Deleting every object version and delete marker in $$BUCKET"; \
	  $(PYTHON) -c "import boto3, sys; boto3.resource('s3', region_name='$(REGION)').Bucket(sys.argv[1]).object_versions.delete()" "$$BUCKET"; \
	else \
	  echo "No BucketName output on $(STACK); skipping bucket cleanup"; \
	fi
	sam delete --stack-name $(STACK) --region $(REGION) --no-prompts
