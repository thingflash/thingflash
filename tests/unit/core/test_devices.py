"""Device create/delete against a moto-faked AWS account, including fail-closed ownership."""

import json
import stat
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import boto3
import pytest

from thingflash.aws import iot
from thingflash.core import devices, executor, registry, state
from thingflash.core.errors import AlreadyExistsError, ThingFlashError, ValidationError
from thingflash.core.manifest import Manifest

ManifestFactory = Callable[..., Manifest]
P = "tf-proj-abc123"
TOPICS = {
    "telemetry": "devices/{thingName}/telemetry",
    "commands": "devices/{thingName}/commands",
}


@pytest.fixture
def manifest(make_manifest: ManifestFactory) -> Manifest:
    return make_manifest(groups=["default", "cameras"], topics=TOPICS)


@pytest.fixture
def target(moto_aws: None, manifest: Manifest, tmp_path: Path) -> executor.Target:
    t = executor.connect(manifest)
    executor.apply(manifest, t, tmp_path)
    return t


def _iot() -> Any:
    return boto3.client("iot", region_name="us-east-1")


def _things() -> list[str]:
    return [t["thingName"] for t in _iot().list_things()["things"]]


def test_create_device_registers_thing_cert_and_files(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    info = devices.create_device(manifest, target, "sensor-01", root=tmp_path)
    thing = f"{P}-sensor-01"
    c = _iot()

    desc = c.describe_thing(thingName=thing)
    assert desc["thingTypeName"] == f"{P}-sensor"
    assert desc["attributes"] == {"thingflash-project": P}
    assert info.thing.thing_id == desc["thingId"]
    assert c.list_things_in_thing_group(thingGroupName=f"{P}-default")["things"] == [thing]
    assert c.list_thing_principals(thingName=thing)["principals"] == [info.thing.certificate_arn]
    cert = c.describe_certificate(certificateId=info.thing.certificate_id)
    assert cert["certificateDescription"]["status"] == "ACTIVE"
    policies = c.list_attached_policies(target=info.thing.certificate_arn)["policies"]
    assert [p["policyName"] for p in policies] == [f"{P}-device-policy"]

    out = Path(info.thing.files_dir)
    assert out == tmp_path / ".thingflash" / "devices" / "sensor-01"
    for name in ("certificate.pem.crt", "private.pem.key", "public.pem.key", "AmazonRootCA1.pem"):
        assert (out / name).read_text().startswith("-----BEGIN")
    assert stat.S_IMODE((out / "private.pem.key").stat().st_mode) == 0o600
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    config = json.loads((out / "device.json").read_text())
    assert config["clientId"] == thing
    assert config["port"] == 8883
    assert config["topics"] == {
        "telemetry": f"{P}/devices/{thing}/telemetry",
        "commands": f"{P}/devices/{thing}/commands",
    }


def test_certificate_is_attached_exclusively(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    calls: list[dict[str, Any]] = []
    target.session.events.register(
        "provide-client-params.iot.AttachThingPrincipal",
        lambda params, **_k: calls.append(dict(params)),
    )
    devices.create_device(manifest, target, "s1", root=tmp_path)
    assert len(calls) == 1
    assert calls[0]["thingName"] == f"{P}-s1"
    assert calls[0]["thingPrincipalType"] == "EXCLUSIVE_THING"


def test_old_sdk_without_exclusive_attachment_fails_closed(
    manifest: Manifest, target: executor.Target, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def old_sdk_client(_session: Any) -> Any:
        # AttachThingPrincipal as modelled by botocore < 1.35.63: no thingPrincipalType.
        model = SimpleNamespace(input_shape=SimpleNamespace(members={"thingName": 1}))
        return SimpleNamespace(
            meta=SimpleNamespace(service_model=SimpleNamespace(operation_model=lambda _n: model))
        )

    monkeypatch.setattr(iot, "client", old_sdk_client)
    with pytest.raises(iot.SdkTooOldError, match="exclusively"):
        devices.create_device(manifest, target, "s1", root=tmp_path)
    monkeypatch.undo()
    assert _things() == []
    assert _iot().list_certificates()["certificates"] == []


def test_installed_sdk_supports_exclusive_attachment(target: executor.Target) -> None:
    iot.require_exclusive_attachment(target.session)


def test_create_requires_apply_first(manifest: Manifest, moto_aws: None, tmp_path: Path) -> None:
    target = executor.connect(manifest)
    with pytest.raises(ThingFlashError, match="not in AWS yet"):
        devices.create_device(manifest, target, "s1", root=tmp_path)
    assert _things() == []


def test_create_validates_name_group_and_duplicates(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    with pytest.raises(ValidationError):
        devices.create_device(manifest, target, "bad name!", root=tmp_path)
    with pytest.raises(ValidationError, match="nope"):
        devices.create_device(manifest, target, "s1", groups=["nope"], root=tmp_path)
    devices.create_device(manifest, target, "s1", root=tmp_path)
    with pytest.raises(AlreadyExistsError):
        devices.create_device(manifest, target, "s1", root=tmp_path)


def test_existing_thing_with_same_name_is_never_adopted_or_rolled_back(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    # Someone else's thing that happens to have the name this device would get.
    _iot().create_thing(
        thingName=f"{P}-s1", attributePayload={"attributes": {"thingflash-project": P}}
    )
    with pytest.raises(iot.OwnershipError, match="Refusing to adopt"):
        devices.create_device(manifest, target, "s1", root=tmp_path)
    assert _things() == [f"{P}-s1"]  # still there: the failed create did not "roll it back"
    assert _iot().list_certificates()["certificates"] == []
    assert registry.list_things(tmp_path) == []


def test_create_rolls_back_only_what_it_created(
    manifest: Manifest, target: executor.Target, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise iot.IoTError("attach failed")

    monkeypatch.setattr(iot, "attach_certificate", boom)
    with pytest.raises(iot.IoTError):
        devices.create_device(manifest, target, "s1", root=tmp_path)
    assert _things() == []
    assert _iot().list_certificates()["certificates"] == []
    assert registry.list_things(tmp_path) == []
    assert not registry.device_dir("s1", tmp_path).exists()


def test_delete_device_removes_cert_and_thing(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    devices.create_device(manifest, target, "s1", root=tmp_path)
    devices.create_device(manifest, target, "s2", root=tmp_path)
    devices.delete_device(manifest, target, "s1", tmp_path)
    assert _things() == [f"{P}-s2"]  # the other device is untouched
    assert len(_iot().list_certificates()["certificates"]) == 1
    assert [t.name for t in registry.list_things(tmp_path)] == ["s2"]
    assert not registry.device_dir("s1", tmp_path).exists()


# --- fail closed ---------------------------------------------------------------


def test_delete_refuses_recreated_thing(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    info = devices.create_device(manifest, target, "s1", root=tmp_path)
    c = _iot()
    arn = info.thing.certificate_arn
    c.detach_thing_principal(thingName=f"{P}-s1", principal=arn)
    c.delete_thing(thingName=f"{P}-s1")
    c.create_thing(thingName=f"{P}-s1", attributePayload={"attributes": {"thingflash-project": P}})
    with pytest.raises(iot.OwnershipError, match="not the one this project created"):
        devices.delete_device(manifest, target, "s1", tmp_path)
    assert _things() == [f"{P}-s1"]
    cert = c.describe_certificate(certificateId=info.thing.certificate_id)
    assert cert["certificateDescription"]["status"] == "ACTIVE"  # nothing changed first


def test_delete_refuses_certificate_shared_with_another_thing(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    info = devices.create_device(manifest, target, "s1", root=tmp_path)
    c = _iot()
    c.create_thing(thingName="NF260601DFF3A2")
    c.attach_thing_principal(thingName="NF260601DFF3A2", principal=info.thing.certificate_arn)
    with pytest.raises(iot.OwnershipError, match="also attached to NF260601DFF3A2"):
        devices.delete_device(manifest, target, "s1", tmp_path)
    assert (
        c.describe_certificate(certificateId=info.thing.certificate_id)["certificateDescription"][
            "status"
        ]
        == "ACTIVE"
    )
    assert set(_things()) == {f"{P}-s1", "NF260601DFF3A2"}


def test_delete_refuses_certificate_with_foreign_policy(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    info = devices.create_device(manifest, target, "s1", root=tmp_path)
    c = _iot()
    c.create_policy(policyName="NanoFarmDevicePolicy", policyDocument='{"Version":"2012-10-17"}')
    c.attach_policy(policyName="NanoFarmDevicePolicy", target=info.thing.certificate_arn)
    with pytest.raises(iot.OwnershipError, match="NanoFarmDevicePolicy"):
        devices.delete_device(manifest, target, "s1", tmp_path)
    assert _things() == [f"{P}-s1"]


def test_delete_refuses_registry_entry_without_thing_id(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    _iot().create_thing(thingName=f"{P}-intruder")
    registry.save_thing(
        registry.Thing(
            name="intruder",
            thing_name=f"{P}-intruder",
            thing_arn=f"arn:aws:iot:us-east-1:{target.account}:thing/{P}-intruder",
        ),
        tmp_path,
    )
    with pytest.raises(ThingFlashError, match="no recorded thing ID"):
        devices.delete_device(manifest, target, "intruder", tmp_path)
    assert _iot().describe_thing(thingName=f"{P}-intruder")


@pytest.mark.parametrize(
    "arn",
    [
        f"arn:aws:iot:ap-northeast-2:123456789012:thing/{P}-s9",  # other region
        f"arn:aws:iot:us-east-1:999999999999:thing/{P}-s9",  # other account
        "arn:aws:iot:us-east-1:123456789012:thing/NF260601DFF3A2",  # not this project
    ],
)
def test_registry_entry_for_other_target_blocks_device_changes(
    manifest: Manifest, target: executor.Target, tmp_path: Path, arn: str
) -> None:
    name = arn.rsplit("/", 1)[-1]
    registry.save_thing(
        registry.Thing(name="s9", thing_name=name, thing_arn=arn, thing_id="x"), tmp_path
    )
    with pytest.raises(state.StateMismatchError):
        devices.create_device(manifest, target, "s1", root=tmp_path)
    with pytest.raises(state.StateMismatchError):
        executor.destroy(manifest, target, tmp_path)
    assert _things() == []


def test_devices_without_state_binding_are_refused(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    devices.create_device(manifest, target, "s1", root=tmp_path)
    (tmp_path / ".thingflash" / "applied.json").unlink()  # state lost or replaced
    with pytest.raises(state.StateMismatchError, match="cannot prove"):
        devices.delete_device(manifest, target, "s1", tmp_path)
    assert _things() == [f"{P}-s1"]


def test_registry_certificate_from_other_region_blocks_delete(
    manifest: Manifest, target: executor.Target, tmp_path: Path
) -> None:
    devices.create_device(manifest, target, "s1", root=tmp_path)
    thing = registry.get_thing("s1", tmp_path)
    thing.certificate_arn = thing.certificate_arn.replace("us-east-1", "ap-northeast-2")
    registry.save_thing(thing, tmp_path)
    with pytest.raises(state.StateMismatchError):
        devices.delete_device(manifest, target, "s1", tmp_path)
    assert _things() == [f"{P}-s1"]
