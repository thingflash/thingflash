from collections.abc import Callable

import pytest
from pydantic import ValidationError as PydanticValidationError

from thingflash.core import planner
from thingflash.core.manifest import Manifest
from thingflash.core.planner import Resource

ManifestFactory = Callable[..., Manifest]
P = "tf-proj-abc123"


def test_desired_resources_are_prefixed(make_manifest: ManifestFactory) -> None:
    manifest = make_manifest(groups=["default", "cameras"])
    names = {(r.type, r.name) for r in planner.desired_resources(manifest)}
    assert names == {
        (planner.THING_TYPE, f"{P}-sensor"),
        (planner.THING_GROUP, f"{P}-default"),
        (planner.THING_GROUP, f"{P}-cameras"),
        (planner.POLICY, f"{P}-device-policy"),
    }


def test_build_plan_all_create_from_empty(make_manifest: ManifestFactory) -> None:
    plan = planner.build_plan(make_manifest(), current=[])
    assert plan.has_changes
    assert all(a.op == planner.CREATE for a in plan.actions)


def test_build_plan_is_noop_when_current_matches(make_manifest: ManifestFactory) -> None:
    manifest = make_manifest()
    plan = planner.build_plan(manifest, current=planner.desired_resources(manifest))
    assert not plan.has_changes


def test_topic_change_updates_policy(make_manifest: ManifestFactory) -> None:
    before = planner.desired_resources(make_manifest(topics={"t": "a/{thingName}"}))
    plan = planner.build_plan(make_manifest(topics={"t": "b/{thingName}"}), current=before)
    assert [(a.op, a.resource_type) for a in plan.changes] == [(planner.UPDATE, planner.POLICY)]


def test_owned_stray_is_deleted_unowned_is_only_forgotten(make_manifest: ManifestFactory) -> None:
    manifest = make_manifest()
    current = planner.desired_resources(manifest) + [
        Resource(planner.THING_GROUP, f"{P}-old"),
        Resource(planner.THING_GROUP, "default"),  # e.g. left over from an old fake apply
    ]
    ops = {a.name: a.op for a in planner.build_plan(manifest, current=current).actions}
    assert ops[f"{P}-old"] == planner.DELETE
    assert ops["default"] == planner.FORGET


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"mode": "allow-all"}, "least-privilege"),
        ({"topics": {"telemetry": "devices/+/telemetry"}}, "wildcard"),
        ({"topics": {"status": "fleet/status"}}, "thingName"),
    ],
)
def test_insecure_manifest_is_rejected(
    make_manifest: ManifestFactory, kwargs: dict[str, object], message: str
) -> None:
    with pytest.raises(PydanticValidationError, match=message):
        make_manifest(**kwargs)
