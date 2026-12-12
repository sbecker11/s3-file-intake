"""Static checks on template.yaml and the state machine definition (CONTRACT.md, Level 1)."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


class _CfnLoader(yaml.SafeLoader):
    pass


def _tag(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {tag_suffix: value}


_CfnLoader.add_multi_constructor("!", _tag)


@pytest.fixture(scope="module")
def template():
    return yaml.load((ROOT / "template.yaml").read_text(), Loader=_CfnLoader)  # noqa: S506 (SafeLoader subclass)


@pytest.fixture(scope="module")
def resources(template):
    return template["Resources"]


def _functions(resources):
    return {k: v for k, v in resources.items() if v["Type"] == "AWS::Serverless::Function"}


def test_every_handler_exists(resources):
    missing = []
    for name, fn in _functions(resources).items():
        module, func = fn["Properties"]["Handler"].rsplit(".", 1)
        path = ROOT / "src" / Path(*module.split("."))
        path = path.with_suffix(".py")
        if not path.is_file():
            missing.append(f"{name}: {path.relative_to(ROOT)}")
            continue
        tree = ast.parse(path.read_text())
        if not any(isinstance(n, ast.FunctionDef) and n.name == func for n in tree.body):
            missing.append(f"{name}: no {func}() in {path.relative_to(ROOT)}")
    assert not missing, missing


def test_asl_substitutions_match(resources):
    asl = (ROOT / "statemachine" / "intake.asl.json").read_text()
    json.loads(asl)
    used = set(re.findall(r"\$\{(\w+)\}", asl))
    declared = set(resources["IntakeStateMachine"]["Properties"]["DefinitionSubstitutions"])
    assert used == declared


def test_bucket_hardening_and_lifecycle(resources):
    props = resources["IntakeBucket"]["Properties"]
    assert props["VersioningConfiguration"]["Status"] == "Enabled"
    assert props["BucketEncryption"]["ServerSideEncryptionConfiguration"]
    assert all(props["PublicAccessBlockConfiguration"].values())
    assert props["NotificationConfiguration"]["EventBridgeConfiguration"]["EventBridgeEnabled"] is True
    rule_ids = {r["Id"] for r in props["LifecycleConfiguration"]["Rules"]}
    assert rule_ids == {
        "incoming-to-glacier-ir-after-30-days",
        "silver-to-standard-ia-after-30-days",
        "expire-athena-results-after-7-days",
        "expire-quarantine-after-90-days",
        "expire-noncurrent-versions-after-30-days",
        "abort-incomplete-multipart-after-7-days",
        "remove-expired-delete-markers",
    }
    statements = resources["IntakeBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    assert any(s["Effect"] == "Deny" and s["Condition"]["Bool"]["aws:SecureTransport"] == "false" for s in statements)


def test_queue_has_dead_letter_queue(resources):
    redrive = resources["IntakeQueue"]["Properties"]["RedrivePolicy"]
    assert redrive["maxReceiveCount"] == 3
    assert redrive["deadLetterTargetArn"] == {"GetAtt": "IntakeDeadLetterQueue.Arn"}


def test_api_requires_key_and_usage_plan(resources):
    auth = resources["IntakeApi"]["Properties"]["Auth"]
    assert auth["ApiKeyRequired"] is True
    assert auth["UsagePlan"]["CreateUsagePlan"] == "PER_API"


def _statements(resources):
    for name, res in resources.items():
        for policy in res.get("Properties", {}).get("Policies", []) or []:
            if isinstance(policy, dict) and "Statement" in policy:
                for st in policy["Statement"]:
                    yield name, st


def test_no_wildcard_resources_except_log_delivery(resources):
    offenders = []
    for name, st in _statements(resources):
        is_log_delivery = name == "IntakeStateMachine" and all(a.startswith("logs:") for a in st["Action"])
        if st.get("Resource") == "*" and not is_log_delivery:
            offenders.append(name)
    assert not offenders, offenders


def test_s3_permissions_scoped_to_prefixes(resources):
    allowed = ("incoming/*", "silver/*", "quarantine/*")
    for name, st in _statements(resources):
        if any(a.startswith("s3:") for a in st["Action"]):
            sub = st["Resource"]["Sub"]
            assert sub.startswith("${IntakeBucket.Arn}/"), name
            assert sub.split("/", 1)[1] in allowed, (name, sub)


def test_no_crud_or_full_table_policies(resources):
    """Added after review: DynamoDB access is inline and per-action, not the SAM CRUD/read templates."""
    for name, res in resources.items():
        for policy in res.get("Properties", {}).get("Policies", []) or []:
            if isinstance(policy, dict):
                assert "DynamoDBCrudPolicy" not in policy, name
                assert "DynamoDBReadPolicy" not in policy, name


def test_alerts_topic_uses_customer_managed_key_cloudwatch_can_use(resources):
    """Added after review: alarms cannot publish to a topic encrypted with alias/aws/sns."""
    assert resources["AlertsTopic"]["Properties"]["KmsMasterKeyId"] == {"Ref": "AlertsKey"}
    statements = resources["AlertsKey"]["Properties"]["KeyPolicy"]["Statement"]
    assert any(s.get("Principal", {}).get("Service") == "cloudwatch.amazonaws.com" for s in statements)


def test_every_function_has_a_retained_log_group(resources):
    for name, fn in _functions(resources).items():
        group = fn["Properties"]["LoggingConfig"]["LogGroup"]["Ref"]
        assert resources[group]["Properties"]["RetentionInDays"] == 30, name


def test_dashboard_body_is_valid_json(resources):
    body = resources["IntakeDashboard"]["Properties"]["DashboardBody"]["Sub"][0]
    rendered = re.sub(r"\$\{[^}]+\}", "x", body)
    widgets = json.loads(rendered)["widgets"]
    assert {w["type"] for w in widgets} >= {"metric", "alarm"}


def test_asl_has_timeout_and_records_failure_cause():
    asl = json.loads((ROOT / "statemachine" / "intake.asl.json").read_text())
    assert asl["TimeoutSeconds"] > 0
    assert ":c" in asl["States"]["MarkFailed"]["Parameters"]["ExpressionAttributeValues"]


# ---------------------------------------------------------------- round two: catalog and query
def _rule(resources, rule_id):
    rules = resources["IntakeBucket"]["Properties"]["LifecycleConfiguration"]["Rules"]
    return next(r for r in rules if r["Id"] == rule_id)


def test_bronze_and_silver_lifecycle(resources):
    bronze = _rule(resources, "incoming-to-glacier-ir-after-30-days")
    assert bronze["Prefix"] == "incoming/" and "ExpirationInDays" not in bronze
    assert bronze["Transitions"] == [{"StorageClass": "GLACIER_IR", "TransitionInDays": 30}]
    assert _rule(resources, "silver-to-standard-ia-after-30-days")["Prefix"] == "silver/"
    assert _rule(resources, "expire-athena-results-after-7-days")["Prefix"] == "athena-results/"


def test_glue_tables_match_schema_file(resources):
    schema = json.loads((ROOT / "schemas" / "silver_tables.json").read_text())["tables"]
    tables = {r["Properties"]["TableInput"]["Name"]: r for r in resources.values() if r["Type"] == "AWS::Glue::Table"}
    assert set(tables) == set(schema)
    assert "fhir_bundles" in tables and "claims_transactions" in tables
    for name, res in tables.items():
        ti = res["Properties"]["TableInput"]
        assert res["Properties"]["DatabaseName"] == {"Ref": "GlueDatabase"}
        sd = ti["StorageDescriptor"]
        assert [c["Name"] for c in sd["Columns"]] == schema[name]
        assert all(c["Type"] == "string" for c in sd["Columns"])
        assert sd["SerdeInfo"]["SerializationLibrary"] == "org.openx.data.jsonserde.JsonSerDe"
        assert sd["Location"] == {"Sub": f"s3://${{IntakeBucket}}/silver/{name}/"}
        params = ti["Parameters"]
        assert params["projection.enabled"] == "true" and params["projection.dt.type"] == "date"
        assert params["projection.dt.format"] == "yyyy-MM-dd"
        assert params["storage.location.template"] == {"Sub": f"s3://${{IntakeBucket}}/silver/{name}/dt=${{!dt}}/"}
        assert ti["PartitionKeys"] == [{"Name": "dt", "Type": "string"}]


def test_generated_glue_block_is_up_to_date():
    import subprocess
    import sys

    result = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, str(ROOT / "scripts" / "gen_glue_tables.py"), "--check"], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_glue_database_name_is_athena_friendly(resources):
    name = resources["GlueDatabase"]["Properties"]["DatabaseInput"]["Name"]
    assert name == {"Sub": "s3_file_intake_${Stage}"}


def test_athena_workgroup_has_cost_guard_and_results_location(resources, template):
    props = resources["AthenaWorkGroup"]["Properties"]
    cfg = props["WorkGroupConfiguration"]
    # not enforced: dbt-athena must be able to write gold tables to gold/ (enforced -> athena-results/tables/)
    assert cfg["EnforceWorkGroupConfiguration"] is False
    assert 10 * 1024**2 <= cfg["BytesScannedCutoffPerQuery"] <= 10 * 1024**3
    assert cfg["ResultConfiguration"]["OutputLocation"] == {"Sub": "s3://${IntakeBucket}/athena-results/"}
    assert cfg["ResultConfiguration"]["EncryptionConfiguration"]["EncryptionOption"] == "SSE_S3"
    assert props["RecursiveDeleteOption"] is True
    assert {"GlueDatabaseName", "AthenaWorkGroupName"} <= set(template["Outputs"])


def test_dashboard_has_custom_metric_widgets(resources):
    body = resources["IntakeDashboard"]["Properties"]["DashboardBody"]["Sub"][0]
    for name in ("FilesByOutcome", "RecordsWritten", "FilesQuarantined"):
        assert f'MetricName=\\"{name}\\"' in body


def test_gold_prefix_never_expires(resources):
    rules = resources["IntakeBucket"]["Properties"]["LifecycleConfiguration"]["Rules"]
    assert not any((r.get("Prefix") or "").startswith("gold") for r in rules)
    assert all(r.get("Prefix") != "" for r in rules if "ExpirationInDays" in r)


def test_weekly_run_dead_man_alarm(resources):
    props = resources["WeeklyRunMissingAlarm"]["Properties"]
    assert props["Namespace"] == "S3FileIntake" and props["MetricName"] == "LastSuccessAgeDays"
    assert props["TreatMissingData"] == "breaching"
    assert props["Period"] * props["EvaluationPeriods"] <= 7 * 86400  # CloudWatch evaluation-range limit
    assert props["AlarmActions"] == [{"Ref": "AlertsTopic"}]
