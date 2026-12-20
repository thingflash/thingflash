"""Real apply/destroy against a moto-faked AWS account, including fail-closed ownership."""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import boto3
import pytest

from thingflash.aws import iot
from thingflash.core import devices, executor, planner, registry, state
from thingflash.core.errors import ManifestValidationError, ThingFlashError
from thingflash.core.manifest import Manifest

ManifestFactory = Callable[..., Manifest]
P = "tf-proj-abc123"
TOPICS = {
    "telemetry": "devices/{thingName}/telemetry",
    "commands": "devices/{thingName}/commands",
}
EMPTY_POLICY = json.dumps({"Version": "2012-10-17", "Statement": []})


@pytest.fixture
def manifest(make_manifest: ManifestFactory) -> Manifest:
    return make_manifest(groups=["default", "cameras"], topics=TOPICS)


@pytest.fixture
def target(moto_aws: None, manifest: Manifest) -> executor.Target:
    return executor.connect(manifest)


def _iot() -> Any:
    return boto3.client("iot", region_name="us-east-1")


def _seed_production(c: Any) -> None:
    """Resources like the ones already running in the real account."""
    c.create_thing_type(thingTypeName="NanoFarmModule")
    c.create_thing_group(thingGroupName="default")
    c.create_thing_group(thingGroupName="NanoFarmDevices")
    c.create_policy(policyName="NanoFarmDevicePolicy", policyDocument=EMPTY_POLICY)
    c.create_thing(thingName="NF260601DFF3A2", thingTypeName="NanoFarmModule")
    c.add_thing_to_thing_group(thingGroupName="NanoFarmDevices", thingName="NF260601DFF3A2")
    for name, pattern in [
        ("alarm_to_backend", "+/+/pub/alarm"),
        ("robot_message_router", "robot/+/pub/#"),
        ("plc_alarm", "$aws/things/+/shadow/update/documents"),
    ]:
        c.create_topic_rule(
            ruleName=name,
            topicRulePayload={
                "sql": f"SELECT * FROM '{pattern}'",
                "actions": [{"republish": {"topic": "x", "roleArn": "arn:aws:iam::1:role/r"}}],
            },
        )


# --- happy path ------------------------------------------------------------------


def test_apply_creates_prefixed_resources_and_is_idempotent(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    result = executor.apply(manifest, target, tmp_path)
    assert result.plan.has_changes
    c = _iot()
    assert c.describe_thing_type(thingTypeName=f"{P}-sensor")
    for g in ("default", "cameras"):
        assert c.describe_thing_group(thingGroupName=f"{P}-{g}")
    doc = json.loads(c.get_policy(policyName=f"{P}-device-policy")["policyDocument"])
    assert f"{target.account}:topic/{P}/devices/" in json.dumps(doc)

    st = state.load_state(tmp_path)
    assert st.binding == state.Binding(target.account, "us-east-1", P)
    assert all(r.arn and r.resource_id for r in st.resources)

    assert not executor.plan(manifest, tmp_path).has_changes
    executor.apply(manifest, target, tmp_path)  # second run adopts only its own resources


def test_topic_change_creates_new_policy_version(
    make_manifest: ManifestFactory, target: executor.Target, tmp_path: Path
) -> None:
    executor.apply(make_manifest(topics=TOPICS), target, tmp_path)
    changed = make_manifest(topics={"telemetry": "data/{thingName}"}, subscribe=[])
    assert executor.plan(changed, tmp_path).changes[0].op == planner.UPDATE
    executor.apply(changed, target, tmp_path)
    doc = _iot().get_policy(policyName=f"{P}-device-policy")["policyDocument"]
    assert f"{P}/data/" in doc and "telemetry" not in doc


def test_apply_refuses_when_existing_rule_would_see_topics(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    _iot().create_topic_rule(
        ruleName="catch_all",
        topicRulePayload={
            "sql": "SELECT * FROM '#'",
            "actions": [{"republish": {"topic": "x", "roleArn": "arn:aws:iam::1:role/r"}}],
        },
    )
    with pytest.raises(executor.TopicOverlapError, match="catch_all"):
        executor.apply(manifest, target, tmp_path)
    assert state.load_applied(tmp_path) == []
    executor.apply(manifest, target, tmp_path, allow_rule_overlap=True)


def test_missing_prefix_is_rejected(make_manifest: ManifestFactory) -> None:
    with pytest.raises(ManifestValidationError, match="prefix"):
        executor.plan(make_manifest(prefix=None))


def test_full_lifecycle_never_touches_other_devices(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    c = _iot()
    _seed_production(c)
    # A stale, unprefixed entry in an old (v1) state file must never be deleted in AWS.
    path = tmp_path / ".thingflash" / "applied.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([{"type": planner.THING_GROUP, "name": "default"}]))

    result = executor.apply(manifest, target, tmp_path)
    assert [r.name for r in result.forgotten] == ["default"]
    info = devices.create_device(manifest, target, "sensor-01", root=tmp_path)
    devices.create_device(manifest, target, "cam-01", groups=["cameras"], root=tmp_path)
    assert info.thing.thing_name == f"{P}-sensor-01"

    destroyed = executor.destroy(manifest, target, tmp_path)
    assert not destroyed.pending
    assert registry.list_things(tmp_path) == []
    assert state.load_applied(tmp_path) == []

    # The "running" fleet is still there and unchanged.
    assert c.describe_thing(thingName="NF260601DFF3A2")["thingTypeName"] == "NanoFarmModule"
    members = c.list_things_in_thing_group(thingGroupName="NanoFarmDevices")["things"]
    assert members == ["NF260601DFF3A2"]
    assert c.describe_thing_group(thingGroupName="default")
    assert c.get_policy(policyName="NanoFarmDevicePolicy")
    assert len(c.list_topic_rules()["rules"]) == 3
    # And nothing of ThingFlash is left behind.
    assert [t["thingName"] for t in c.list_things()["things"]] == ["NF260601DFF3A2"]
    assert {p["policyName"] for p in c.list_policies()["policies"]} == {"NanoFarmDevicePolicy"}
    assert c.list_certificates()["certificates"] == []


def test_destroy_keeps_thing_type_pending_while_aws_requires_wait(
    manifest: Manifest, target: executor.Target, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor.apply(manifest, target, tmp_path)
    monkeypatch.setattr(iot, "delete_thing_type", lambda *a, **k: False)
    result = executor.destroy(manifest, target, tmp_path)
    assert [r.name for r in result.pending] == [f"{P}-sensor"]
    st = state.load_state(tmp_path)
    assert [(r.name, r.status) for r in st.resources] == [(f"{P}-sensor", executor.PENDING_DELETE)]
    assert st.binding is not None  # still bound while something remains
    # Re-applying re-uses (un-deprecates) the type this project created.
    monkeypatch.undo()
    executor.apply(manifest, target, tmp_path)
    assert not executor.plan(manifest, tmp_path).has_changes


def test_thing_type_change_with_devices_is_refused(
    make_manifest: ManifestFactory, target: executor.Target, tmp_path: Path
) -> None:
    manifest = make_manifest(topics=TOPICS)
    executor.apply(manifest, target, tmp_path)
    devices.create_device(manifest, target, "s1", root=tmp_path)
    with pytest.raises(ThingFlashError, match="thingType"):
        executor.apply(make_manifest(topics=TOPICS, thing_type="camera"), target, tmp_path)


# --- fail closed: same-prefix collisions (resource exists, never created by us) ---


@pytest.mark.parametrize(
    ("kind", "create"),
    [
        (
            "Thing type",
            lambda c: c.create_thing_type(
                thingTypeName=f"{P}-sensor",
                thingTypeProperties={"thingTypeDescription": f"ThingFlash project {P}"},
            ),
        ),
        (
            "Thing group",
            lambda c: c.create_thing_group(
                thingGroupName=f"{P}-default",
                thingGroupProperties={
                    "attributePayload": {"attributes": {"thingflash-project": P}}
                },
            ),
        ),
        (
            "Policy",
            lambda c: c.create_policy(policyName=f"{P}-device-policy", policyDocument=EMPTY_POLICY),
        ),
    ],
)
def test_apply_never_adopts_same_named_resource(
    manifest: Manifest, target: executor.Target, tmp_path: Path, kind: str, create: Any
) -> None:
    # Even with the right markers, a resource this project's state did not create is refused.
    create(_iot())
    with pytest.raises(iot.OwnershipError, match=kind):
        executor.apply(manifest, target, tmp_path)
    assert _iot().list_certificates()["certificates"] == []
    if kind == "Policy":  # not updated to ThingFlash's document
        assert _iot().get_policy(policyName=f"{P}-device-policy")["policyDocument"] == EMPTY_POLICY


def test_deprecated_foreign_thing_type_is_not_undeprecated(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    c = _iot()
    c.create_thing_type(thingTypeName=f"{P}-sensor")
    c.deprecate_thing_type(thingTypeName=f"{P}-sensor")
    with pytest.raises(iot.OwnershipError):
        executor.apply(manifest, target, tmp_path)
    assert c.describe_thing_type(thingTypeName=f"{P}-sensor")["thingTypeMetadata"]["deprecated"]


# --- fail closed: resource deleted and re-created outside ThingFlash ------------


def test_recreated_group_is_neither_adopted_nor_deleted(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    executor.apply(manifest, target, tmp_path)
    c = _iot()
    c.delete_thing_group(thingGroupName=f"{P}-cameras")
    c.create_thing_group(
        thingGroupName=f"{P}-cameras",
        thingGroupProperties={"attributePayload": {"attributes": {"thingflash-project": P}}},
    )
    with pytest.raises(iot.OwnershipError, match="not the one this project created"):
        executor.apply(manifest, target, tmp_path)
    with pytest.raises(iot.OwnershipError):
        executor.destroy(manifest, target, tmp_path)
    assert c.describe_thing_group(thingGroupName=f"{P}-cameras")


def test_recreated_policy_is_not_updated_or_deleted(
    make_manifest: ManifestFactory, target: executor.Target, tmp_path: Path
) -> None:
    manifest = make_manifest(topics=TOPICS)
    executor.apply(manifest, target, tmp_path)
    c = _iot()
    c.delete_policy(policyName=f"{P}-device-policy")
    c.create_policy(policyName=f"{P}-device-policy", policyDocument=EMPTY_POLICY)
    changed = make_manifest(topics={"telemetry": "data/{thingName}"}, subscribe=[])
    with pytest.raises(iot.OwnershipError):
        executor.apply(changed, target, tmp_path)
    with pytest.raises(iot.OwnershipError):
        executor.destroy(manifest, target, tmp_path)
    assert c.get_policy(policyName=f"{P}-device-policy")["policyDocument"] == EMPTY_POLICY


def test_policy_with_foreign_targets_is_not_deleted(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    executor.apply(manifest, target, tmp_path)
    c = _iot()
    foreign = c.create_keys_and_certificate(setAsActive=True)["certificateArn"]
    c.attach_policy(policyName=f"{P}-device-policy", target=foreign)
    with pytest.raises(iot.OwnershipError, match="still attached"):
        executor.destroy(manifest, target, tmp_path)
    assert c.get_policy(policyName=f"{P}-device-policy")


# --- fail closed: stale state / changed account, region or prefix --------------


def _rebind(root: Path, **changes: str) -> None:
    st = state.load_state(root)
    assert st.binding is not None
    state.save_state(st.resources, replace(st.binding, **changes), root)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("account", "999999999999", "AWS account"),
        ("region", "ap-northeast-2", "region"),
        ("prefix", "tf-other-ffffff", "project prefix"),
    ],
)
def test_state_bound_to_other_target_refuses_everything(
    manifest: Manifest,
    target: executor.Target,
    tmp_path: Path,
    field: str,
    value: str,
    message: str,
) -> None:
    executor.apply(manifest, target, tmp_path)
    devices.create_device(manifest, target, "s1", root=tmp_path)
    _rebind(tmp_path, **{field: value})
    for action in (
        lambda: executor.apply(manifest, target, tmp_path),
        lambda: executor.destroy(manifest, target, tmp_path),
        lambda: devices.create_device(manifest, target, "s2", root=tmp_path),
        lambda: devices.delete_device(manifest, target, "s1", tmp_path),
    ):
        with pytest.raises(state.StateMismatchError, match=message):
            action()
    assert [t["thingName"] for t in _iot().list_things()["things"]] == [f"{P}-s1"]


def test_changed_manifest_region_is_refused(
    make_manifest: ManifestFactory, moto_aws: None, tmp_path: Path
) -> None:
    manifest = make_manifest(topics=TOPICS)
    executor.apply(manifest, executor.connect(manifest), tmp_path)
    moved = make_manifest(topics=TOPICS, region="eu-west-1")
    with pytest.raises(state.StateMismatchError, match="region"):
        executor.apply(moved, executor.connect(moved), tmp_path)
    assert boto3.client("iot", region_name="eu-west-1").list_thing_groups()["thingGroups"] == []


def test_legacy_state_entry_with_prefix_is_never_deleted(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    # v1 state had no IDs: a prefixed entry there cannot be proven ours.
    _iot().create_thing_group(thingGroupName=f"{P}-legacy")
    path = tmp_path / ".thingflash" / "applied.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([{"type": planner.THING_GROUP, "name": f"{P}-legacy"}]))
    with pytest.raises(iot.OwnershipError):
        executor.apply(manifest, target, tmp_path)
    assert _iot().describe_thing_group(thingGroupName=f"{P}-legacy")
