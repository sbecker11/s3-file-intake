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
        "expire-incoming-after-7-days",
        "processed-to-standard-ia-after-30-days",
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
    allowed = ("incoming/*", "processed/*", "quarantine/*")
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
