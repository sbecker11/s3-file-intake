# s3-file-intake developer commands. Run `make help` for a list.
STACK ?= s3-file-intake-dev
REGION ?= us-west-2
PYTHON ?= python

.DEFAULT_GOAL := help
.PHONY: help install lint test validate build deploy smoke generate verify dbt-build report logs destroy

help: ## List targets
	@grep -E '^[a-z]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

install: ## Install development dependencies
	$(PYTHON) -m pip install -r requirements-dev.txt -r analytics/requirements.txt

lint: ## Ruff and cfn-lint
	ruff check src tests generator scripts bi_report
	ruff format --check src tests generator scripts bi_report
	cfn-lint template.yaml

test: ## Unit tests with the 85% branch-coverage gate
	$(PYTHON) -m pytest --cov=src --cov=generator --cov=bi_report --cov-branch --cov-report=term-missing --cov-fail-under=85

validate: ## sam validate --lint
	sam validate --lint --region $(REGION)

build: ## sam build
	sam build --region $(REGION)

deploy: build ## sam deploy; set ALERT_EMAIL to (re)set the alert address (first time: `sam deploy --guided`)
	sam deploy --stack-name $(STACK) --region $(REGION) \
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
