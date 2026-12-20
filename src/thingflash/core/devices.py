from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from thingflash.aws import iot
from thingflash.core import naming, planner, registry, state
from thingflash.core.errors import AlreadyExistsError, ThingFlashError, ValidationError
from thingflash.core.executor import Target, verify_binding
from thingflash.core.manifest import Manifest
from thingflash.core.registry import Thing

ROOT_CA_PATH = Path(__file__).resolve().parent.parent / "aws" / "certs" / "AmazonRootCA1.pem"
MQTT_PORT = 8883

CERT_FILE = "certificate.pem.crt"
KEY_FILE = "private.pem.key"
PUBLIC_KEY_FILE = "public.pem.key"
ROOT_CA_FILE = "AmazonRootCA1.pem"
CONFIG_FILE = "device.json"


@dataclass
class DeviceInfo:
    thing: Thing
    endpoint: str
    topics: dict[str, str]
    files: dict[str, str]


def create_device(
    manifest: Manifest,
    target: Target,
    name: str,
    *,
    groups: list[str] | None = None,
    root: Path | None = None,
) -> DeviceInfo:
    root = root or Path.cwd()
    prefix = manifest.prefix
    naming.validate_device_name(name)
    if registry.find_thing(name, root) is not None:
        raise AlreadyExistsError(
            f"Device {name!r} already exists in this project.",
            hint=f"Use `thingflash things show {name}`, or delete it first.",
        )

    groups = groups or manifest.fleet.groups[:1]
    unknown = [g for g in groups if g not in manifest.fleet.groups]
    if unknown:
        raise ValidationError(
            f"Unknown group(s): {', '.join(unknown)}",
            code="UNKNOWN_GROUP",
            hint=f"Groups in thingflash.yaml: {', '.join(manifest.fleet.groups)}.",
        )
    verify_binding(manifest, target, root)
    _require_applied(manifest, root)
    iot.require_exclusive_attachment(target.session)

    thing_name = naming.thing_name(prefix, name)
    thing_type = naming.thing_type_name(prefix, manifest.fleet.thing_type)
    policy = naming.policy_name(prefix)
    group_names = [naming.thing_group_name(prefix, g) for g in groups]
    endpoint = iot.describe_endpoint(target.session)

    created = iot.create_thing(target.session, thing_name, thing_type, prefix)
    creds: iot.DeviceCredentials | None = None
    try:
        for group in group_names:
            iot.add_to_group(target.session, thing_name, group)
        creds = iot.create_certificate(target.session)
        iot.attach_certificate(target.session, thing_name, creds.certificate_arn, policy)
        thing = Thing(
            name=name,
            thing_name=thing_name,
            thing_type=thing_type,
            thing_arn=created.arn,
            thing_id=created.resource_id,
            certificate_id=creds.certificate_id,
            certificate_arn=creds.certificate_arn,
            groups=group_names,
            files_dir=str(registry.device_dir(name, root)),
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        topics = naming.device_topics(prefix, manifest.mqtt.topics, thing_name)
        info = _write_files(thing, creds, endpoint, topics, manifest)
    except BaseException:
        # Roll back only what this call created (its thing ID and certificate).
        iot.delete_device(
            target.session,
            thing_name,
            prefix,
            thing_id=created.resource_id,
            certificate_id=creds.certificate_id if creds else None,
            certificate_arn=creds.certificate_arn if creds else None,
            policy=policy,
            groups=group_names,
        )
        shutil.rmtree(registry.device_dir(name, root), ignore_errors=True)
        raise
    registry.save_thing(thing, root)
    return info


def delete_device(
    manifest: Manifest,
    target: Target,
    name: str,
    root: Path | None = None,
    *,
    keep_files: bool = False,
) -> Thing:
    root = root or Path.cwd()
    thing = registry.get_thing(name, root)
    prefix = manifest.prefix
    verify_binding(manifest, target, root)
    if not thing.thing_id:
        raise ThingFlashError(
            f"Device {name!r} has no recorded thing ID, so ThingFlash cannot prove it "
            "created it. Refusing to delete it.",
            code="NOT_OWNED",
        )
    iot.delete_device(
        target.session,
        thing.thing_name,
        prefix,
        thing_id=thing.thing_id,
        certificate_id=thing.certificate_id or None,
        certificate_arn=thing.certificate_arn or None,
        policy=naming.policy_name(prefix),
        groups=thing.groups,
    )
    registry.remove_thing(name, root)
    if not keep_files:
        shutil.rmtree(registry.device_dir(name, root), ignore_errors=True)
    return thing


def load_device_config(name: str, root: Path | None = None) -> dict[str, object]:
    path = registry.device_dir(name, root) / CONFIG_FILE
    if not path.exists():
        raise ThingFlashError(
            f"No connection files for device {name!r} at {path.parent}.",
            code="NO_DEVICE_FILES",
            hint="The private key is only available when the device is created. "
            "Delete and re-create the device to get new credentials.",
        )
    data: dict[str, object] = json.loads(path.read_text())
    return data


def _require_applied(manifest: Manifest, root: Path) -> None:
    applied = {(r.type, r.name) for r in state.load_applied(root) if not r.status}
    needed = [r for r in planner.desired_resources(manifest) if (r.type, r.name) not in applied]
    if needed:
        raise ThingFlashError(
            "The project's thing type, groups and policy are not in AWS yet.",
            code="NOT_APPLIED",
            hint="Run `thingflash apply` first.",
        )


def _write_files(
    thing: Thing,
    creds: iot.DeviceCredentials,
    endpoint: str,
    topics: dict[str, str],
    manifest: Manifest,
) -> DeviceInfo:
    out = Path(thing.files_dir)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    _write(out / CERT_FILE, creds.certificate_pem, 0o644)
    _write(out / KEY_FILE, creds.private_key, 0o600)
    _write(out / PUBLIC_KEY_FILE, creds.public_key, 0o644)
    _write(out / ROOT_CA_FILE, ROOT_CA_PATH.read_text(), 0o644)
    files = {
        "certificate": CERT_FILE,
        "privateKey": KEY_FILE,
        "publicKey": PUBLIC_KEY_FILE,
        "rootCA": ROOT_CA_FILE,
    }
    config = {
        "project": manifest.prefix,
        "thingName": thing.thing_name,
        "clientId": thing.thing_name,
        "endpoint": endpoint,
        "port": MQTT_PORT,
        "region": manifest.aws.region,
        "certificateId": thing.certificate_id,
        "topics": topics,
        "files": files,
    }
    _write(out / CONFIG_FILE, json.dumps(config, indent=2) + "\n", 0o644)
    return DeviceInfo(thing=thing, endpoint=endpoint, topics=topics, files=files)


def _write(path: Path, content: str, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as handle:
        handle.write(content)
    os.chmod(path, mode)
