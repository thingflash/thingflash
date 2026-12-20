from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

import boto3

from thingflash.aws import iot, sts
from thingflash.aws.session import build_session
from thingflash.core import naming, planner, registry, state
from thingflash.core.errors import ThingFlashError
from thingflash.core.manifest import Manifest
from thingflash.core.planner import Plan, Resource

PENDING_DELETE = "pending-delete"


class TopicOverlapError(ThingFlashError):
    code = "TOPIC_RULE_OVERLAP"


@dataclass
class Target:
    session: boto3.session.Session
    account: str
    region: str
    arn: str
    profile: str | None = None

    @property
    def principal(self) -> str:
        return self.arn.rsplit(":", 1)[-1]


@dataclass
class ApplyResult:
    plan: Plan
    applied: list[Resource]
    forgotten: list[Resource] = field(default_factory=list)


@dataclass
class DestroyResult:
    removed: list[str] = field(default_factory=list)
    pending: list[Resource] = field(default_factory=list)


def connect(manifest: Manifest) -> Target:
    session = build_session(profile=manifest.aws.profile, region=manifest.aws.region)
    identity = sts.get_caller_identity(session)
    return Target(
        session=session,
        account=identity.account,
        region=manifest.aws.region,
        arn=identity.arn,
        profile=manifest.aws.profile,
    )


def plan(manifest: Manifest, root: Path | None = None) -> Plan:
    root = root or Path.cwd()
    return planner.build_plan(manifest, state.load_applied(root))


def find_rule_overlaps(manifest: Manifest, rules: dict[str, str]) -> list[str]:
    prefix = manifest.prefix
    topics = naming.project_topics(prefix, manifest.mqtt.topics)
    return [
        f"rule '{rule}' ({topic_filter}) matches {topic}"
        for rule, topic_filter in sorted(rules.items())
        for topic in topics.values()
        if naming.filter_matches_template(topic_filter, topic, prefix)
    ]


def check_isolation(manifest: Manifest, target: Target) -> None:
    overlaps = find_rule_overlaps(manifest, iot.list_topic_rule_patterns(target.session))
    if overlaps:
        raise TopicOverlapError(
            "Existing IoT topic rules would receive this project's messages:\n  "
            + "\n  ".join(overlaps),
            hint="Change mqtt.topics in thingflash.yaml so no existing rule matches, "
            "or pass --allow-rule-overlap if that is intended.",
        )


def apply(
    manifest: Manifest,
    target: Target,
    root: Path | None = None,
    *,
    allow_rule_overlap: bool = False,
) -> ApplyResult:
    root = root or Path.cwd()
    prefix = manifest.prefix
    naming.project_topics(prefix, manifest.mqtt.topics)  # validate topics before any change
    st = verify_binding(manifest, target, root)
    if not allow_rule_overlap:
        check_isolation(manifest, target)

    binding = state.Binding(account=target.account, region=target.region, prefix=prefix)
    current_plan = plan(manifest, root)
    current = {(r.type, r.name): r for r in st.resources}
    desired = planner.desired_resources(manifest)
    desired_keys = {(r.type, r.name) for r in desired}
    document = naming.device_policy_document(
        prefix,
        manifest.mqtt.topics,
        region=target.region,
        account=target.account,
        subscribe=manifest.mqtt.subscribe,
    )

    stale_type = [
        r
        for key, r in current.items()
        if r.type == planner.THING_TYPE and key not in desired_keys and naming.owns(prefix, r.name)
    ]
    if stale_type and registry.list_things(root):
        raise ThingFlashError(
            "fleet.thingType changed while devices exist.",
            code="THING_TYPE_IN_USE",
            hint="Delete the devices first (`thingflash things delete <name>`).",
        )

    def save() -> None:
        state.save_state(list(current.values()), binding, root)

    for resource in desired:
        recorded = current.get((resource.type, resource.name))
        recorded_id = recorded.resource_id if recorded else None
        if resource.type == planner.THING_TYPE:
            created = iot.ensure_thing_type(
                target.session, resource.name, prefix, recorded_id=recorded_id
            )
        elif resource.type == planner.THING_GROUP:
            created = iot.ensure_thing_group(
                target.session, resource.name, prefix, recorded_id=recorded_id
            )
        else:
            created = iot.ensure_policy(
                target.session, resource.name, document, prefix, recorded_id=recorded_id
            )
        current[(resource.type, resource.name)] = replace(
            resource, arn=created.arn, resource_id=created.resource_id, status=""
        )
        save()

    forgotten: list[Resource] = []
    for key, resource in list(current.items()):
        if key in desired_keys:
            continue
        if naming.owns(prefix, resource.name):
            _delete_resource(target, resource, prefix)
        else:
            forgotten.append(resource)
        del current[key]
        save()

    return ApplyResult(plan=current_plan, applied=list(current.values()), forgotten=forgotten)


def verify_binding(
    manifest: Manifest, target: Target, root: Path | None = None
) -> state.ProjectState:
    root = root or Path.cwd()
    prefix = manifest.prefix
    st = state.load_state(root)
    state.check_binding(st, account=target.account, region=target.region, prefix=prefix)
    things = registry.list_things(root)
    if things and st.binding is None:
        raise state.StateMismatchError(
            "Devices are recorded locally but the project state has no account/region "
            "binding, so ThingFlash cannot prove they belong to this account. "
            "Refusing to change AWS.",
            hint="Check .thingflash/ (was applied.json deleted or replaced?).",
        )
    arn_prefix = f"arn:aws:iot:{target.region}:{target.account}:thing/"
    cert_prefix = f"arn:aws:iot:{target.region}:{target.account}:cert/"
    for thing in things:
        cert_ok = not thing.certificate_arn or thing.certificate_arn.startswith(cert_prefix)
        if (
            not thing.thing_arn.startswith(arn_prefix)
            or not naming.owns(prefix, thing.thing_name)
            or not cert_ok
        ):
            raise state.StateMismatchError(
                f"Device {thing.name!r} ({thing.thing_arn or 'no ARN'}) is not in account "
                f"{target.account} / {target.region} / project {prefix}. Refusing to change AWS."
            )
    return st


def destroy(manifest: Manifest, target: Target, root: Path | None = None) -> DestroyResult:
    from thingflash.core import devices  # local import: devices imports executor

    root = root or Path.cwd()
    prefix = manifest.prefix
    st = verify_binding(manifest, target, root)
    result = DestroyResult()

    for thing in registry.list_things(root):
        devices.delete_device(manifest, target, thing.name, root)
        result.removed.append(f"IoT::Thing {thing.thing_name}")

    remaining: list[Resource] = []
    order = {planner.THING_GROUP: 0, planner.POLICY: 1, planner.THING_TYPE: 2}
    for resource in sorted(st.resources, key=lambda r: order.get(r.type, 9)):
        if not naming.owns(prefix, resource.name):
            continue  # never created by this project: just forget it
        if _delete_resource(target, resource, prefix):
            result.removed.append(f"{resource.type} {resource.name}")
        else:
            pending = replace(resource, status=PENDING_DELETE)
            remaining.append(pending)
            result.pending.append(pending)
        state.save_state(remaining + _not_yet(st.resources, resource, order), st.binding, root)
    state.save_state(remaining, st.binding, root)
    return result


def _not_yet(resources: list[Resource], current: Resource, order: dict[str, int]) -> list[Resource]:
    ordered = sorted(resources, key=lambda r: order.get(r.type, 9))
    return ordered[ordered.index(current) + 1 :]


def _delete_resource(target: Target, resource: Resource, prefix: str) -> bool:
    rid = resource.resource_id or None
    if resource.type == planner.THING_GROUP:
        iot.delete_thing_group(target.session, resource.name, prefix, recorded_id=rid)
    elif resource.type == planner.POLICY:
        iot.delete_policy(target.session, resource.name, prefix, recorded_id=rid)
    elif resource.type == planner.THING_TYPE:
        return iot.delete_thing_type(target.session, resource.name, prefix, recorded_id=rid)
    return True
