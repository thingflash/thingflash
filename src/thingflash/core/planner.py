from __future__ import annotations

from dataclasses import dataclass, field

from thingflash.core import naming
from thingflash.core.manifest import Manifest

CREATE = "create"
UPDATE = "update"
DELETE = "delete"
NOOP = "noop"
FORGET = "forget"  # in local state but not this project's: dropped from state, never deleted

_OP_PREFIX = {CREATE: "+", UPDATE: "~", DELETE: "-", NOOP: " ", FORGET: "x"}


THING_TYPE = "IoT::ThingType"
THING_GROUP = "IoT::ThingGroup"
POLICY = "IoT::Policy"


@dataclass(frozen=True)
class Resource:
    type: str
    name: str
    arn: str = field(default="", compare=False)
    fingerprint: str = field(default="", compare=False)
    status: str = field(default="", compare=False)
    resource_id: str = field(default="", compare=False)  # creation-unique ID from AWS


@dataclass
class Action:
    op: str
    resource_type: str
    name: str

    @property
    def prefix(self) -> str:
        return _OP_PREFIX.get(self.op, "?")


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def changes(self) -> list[Action]:
        return [a for a in self.actions if a.op != NOOP]

    @property
    def has_changes(self) -> bool:
        return bool(self.changes)


def desired_resources(manifest: Manifest) -> list[Resource]:
    prefix = manifest.prefix
    resources = [Resource(THING_TYPE, naming.thing_type_name(prefix, manifest.fleet.thing_type))]
    resources += [
        Resource(THING_GROUP, naming.thing_group_name(prefix, group))
        for group in manifest.fleet.groups
    ]
    resources.append(
        Resource(
            POLICY,
            naming.policy_name(prefix),
            fingerprint=naming.policy_fingerprint(
                prefix, manifest.mqtt.topics, manifest.mqtt.subscribe
            ),
        )
    )
    return resources


def security_warnings(manifest: Manifest) -> list[str]:
    warnings: list[str] = []
    if not manifest.mqtt.topics:
        warnings.append("No mqtt.topics: devices can connect but not publish or subscribe.")
    return warnings


def build_plan(manifest: Manifest, current: list[Resource]) -> Plan:
    desired = desired_resources(manifest)
    current_by_key = {(r.type, r.name): r for r in current}
    desired_set = set(desired)

    actions: list[Action] = []
    for resource in desired:
        existing = current_by_key.get((resource.type, resource.name))
        if existing is None or existing.status:
            op = CREATE
        elif resource.fingerprint and existing.fingerprint != resource.fingerprint:
            op = UPDATE
        else:
            op = NOOP
        actions.append(Action(op, resource.type, resource.name))
    warnings = security_warnings(manifest)
    for resource in current:
        if resource in desired_set:
            continue
        if naming.owns(manifest.prefix, resource.name):
            actions.append(Action(DELETE, resource.type, resource.name))
        else:
            actions.append(Action(FORGET, resource.type, resource.name))
            warnings.append(
                f"{resource.type} {resource.name} has no '{manifest.prefix}-' prefix: it is only "
                "removed from local state and never deleted in AWS."
            )

    return Plan(actions=actions, warnings=warnings)
