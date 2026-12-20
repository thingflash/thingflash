import re

import pytest

from thingflash.core import naming
from thingflash.core.errors import ValidationError

P = "tf-proj-abc123"
T = "devices/{thingName}/telemetry"


def test_generate_prefix_is_unique_and_valid() -> None:
    a, b = naming.generate_prefix("Thingflash_Robot Fleet"), naming.generate_prefix("x")
    assert a.startswith("tf-thingflash-robot-fle")
    assert naming.validate_prefix(a) == a
    assert naming.generate_prefix("same") != naming.generate_prefix("same")
    assert naming.PREFIX_RE.match(b)


@pytest.mark.parametrize("bad", ["proj", "TF-proj", "tf-", "tf-proj-", "tf-a/b", "tf-a b"])
def test_invalid_prefix_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        naming.validate_prefix(bad)


def test_resource_names_are_prefixed() -> None:
    assert naming.thing_name(P, "sensor-01") == f"{P}-sensor-01"
    assert naming.thing_group_name(P, "default") == f"{P}-default"
    assert naming.thing_type_name(P, "esp32") == f"{P}-esp32"
    assert naming.policy_name(P) == f"{P}-device-policy"
    assert naming.owns(P, f"{P}-default")
    assert not naming.owns(P, "default")
    assert not naming.owns(P, "tf-proj-abc1234-x")


def test_topics_live_under_prefix() -> None:
    topics = naming.device_topics(P, {"telemetry": T}, f"{P}-s1")
    assert topics == {"telemetry": f"{P}/devices/{P}-s1/telemetry"}


@pytest.mark.parametrize(
    "bad", ["devices/+/{thingName}", "a/#/{thingName}", "a/*", "$aws/things/{thingName}", "", "/"]
)
def test_bad_topic_templates_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        naming.topic_template(P, bad)


def test_policy_fingerprint_tracks_topics() -> None:
    a = naming.policy_fingerprint(P, {"telemetry": T})
    assert a == naming.policy_fingerprint(P, {"telemetry": T})
    assert a != naming.policy_fingerprint(P, {"telemetry": "devices/{thingName}/data"})


TEMPLATE = f"{P}/devices/{{thingName}}/telemetry"


@pytest.mark.parametrize(
    ("topic_filter", "matches"),
    [
        # Rules that exist in the real account: none may see ThingFlash topics.
        ("+/+/pub/alarm", False),
        ("robot/+/pub/#", False),
        ("nanofarm/+/pub/snapshot", False),
        ("$aws/things/+/shadow/update/documents", False),
        # Filters that would see them.
        ("#", True),
        ("+/devices/+/telemetry", True),
        (f"{P}/#", True),
        (f"{P}/devices/+/telemetry", True),
        (f"{P}/devices/{P}-s1/telemetry", True),
        ("+/+/+/+", True),
        # Filters that would not.
        (f"{P}/devices/other-device/telemetry", False),
        ("+/devices/+", False),
        ("tf-other-ffffff/#", False),
        ("+/+/+/+/+", False),
    ],
)
def test_filter_matches_template(topic_filter: str, matches: bool) -> None:
    assert naming.filter_matches_template(topic_filter, TEMPLATE, P) is matches


# --- per-device topic isolation ---------------------------------------------------


@pytest.mark.parametrize(
    ("template", "reason"),
    [
        ("status/all", "{thingName}"),  # fixed topic: shared by every device
        ("devices/status", "{thingName}"),
        ("devices/{thingName}-x/telemetry", "{thingName}"),  # not a whole level
        ("devices/x{thingName}", "{thingName}"),
        ("a/{thingName}/b/{thingName}", "{thingName}"),  # twice
        ("devices/{thingname}/t", "{thingName}"),  # wrong case = no variable
        ("devices/{thingName}/{other}", "braces"),
        ("devices//{thingName}", "empty level"),
        ("devices/{thingName}/", "empty level"),
        (f"devices/{P}-s2/{{thingName}}", "could equal a thing name"),
        ("a/b/c/d/e/f/g/{thingName}", "levels"),
    ],
)
def test_device_topic_must_be_private(template: str, reason: str) -> None:
    with pytest.raises(ValidationError, match=re.escape(reason)):
        naming.topic_template(P, template)


def test_manifest_validation_rejects_shared_topic(tmp_path: object) -> None:
    from pathlib import Path

    from thingflash.core.errors import ManifestValidationError
    from thingflash.core.manifest import load_manifest
    from thingflash.core.scaffold import ProjectConfig, render_manifest

    text = render_manifest(ProjectConfig(name="proj", prefix=P)).replace(
        "status: devices/{thingName}/status", "status: devices/status"
    )
    path = Path(str(tmp_path)) / "thingflash.yaml"
    path.write_text(text)
    with pytest.raises(ManifestValidationError, match="thingName"):
        load_manifest(path)


VALID_TEMPLATES = [
    "devices/{thingName}/telemetry",
    "devices/{thingName}/commands",
    "{thingName}",
    "{thingName}/devices",
    "x/{thingName}",
    "devices/x/{thingName}",
]
THINGS = [f"{P}-a", f"{P}-b", f"{P}-a-b", f"{P}-devices", f"{P}-x", f"{P}-telemetry"]


def test_topics_of_different_devices_never_collide() -> None:
    """Exhaustive over awkward names: no topic belongs to two devices."""
    owner: dict[str, str] = {}
    templates = {f"t{i}": t for i, t in enumerate(VALID_TEMPLATES)}
    for thing in THINGS:
        for t in naming.device_topics(P, templates, thing).values():
            assert owner.setdefault(t, thing) == thing, f"{t} shared by {owner[t]} and {thing}"


def test_topics_of_different_projects_never_collide() -> None:
    q = "tf-proj-abc1234"  # a prefix that extends this one
    mine = set(naming.device_topics(P, {"t": "devices/{thingName}/t"}, f"{P}-a").values())
    other = set(naming.device_topics(q, {"t": "devices/{thingName}/t"}, f"{q}-a").values())
    assert not mine & other
