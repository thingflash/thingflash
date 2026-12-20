from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import boto3
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    EndpointConnectionError,
    NoCredentialsError,
)

from thingflash.aws.session import AWSUnavailableError, make_client
from thingflash.core.errors import ThingFlashError
from thingflash.core.naming import PROJECT_ATTRIBUTE, PROJECT_TAG

_MAX_POLICY_VERSIONS = 5
_CERT_DELETE_RETRIES = 10
_CERT_DELETE_WAIT_S = 1.0


class IoTError(ThingFlashError):
    code = "AWS_IOT_ERROR"


class OwnershipError(ThingFlashError):
    code = "NOT_OWNED"


class SdkTooOldError(ThingFlashError):
    code = "AWS_SDK_TOO_OLD"


# boto3/botocore 1.35.63 (2024-11-15) added AttachThingPrincipal.thingPrincipalType.
EXCLUSIVE_THING = "EXCLUSIVE_THING"
MIN_BOTOCORE_FOR_EXCLUSIVE = "1.35.63"


def require_exclusive_attachment(session: boto3.session.Session) -> None:
    model = client(session).meta.service_model.operation_model("AttachThingPrincipal")
    member = model.input_shape.members.get("thingPrincipalType")
    if member is None or EXCLUSIVE_THING not in (getattr(member, "enum", None) or []):
        import botocore

        raise SdkTooOldError(
            f"The installed AWS SDK (botocore {botocore.__version__}) cannot attach a "
            "certificate exclusively to one thing. Refusing to create devices without it.",
            hint=f"Upgrade boto3/botocore to {MIN_BOTOCORE_FOR_EXCLUSIVE} or newer "
            "(e.g. `pipx upgrade thingflash`).",
        )


@dataclass
class DeviceCredentials:
    certificate_id: str
    certificate_arn: str
    certificate_pem: str
    private_key: str
    public_key: str


@contextmanager
def aws_errors(action: str) -> Iterator[None]:
    try:
        yield
    except NoCredentialsError as exc:
        raise AWSUnavailableError(
            "No AWS credentials found.", hint="Run `thingflash init` or `aws configure`."
        ) from exc
    except EndpointConnectionError as exc:
        raise AWSUnavailableError(
            "Could not reach AWS IoT (offline?).", hint="Check your network connection."
        ) from exc
    except ClientError as exc:
        err = exc.response.get("Error", {})
        code, message = err.get("Code", ""), err.get("Message", str(exc))
        hint = None
        if code in {"AccessDeniedException", "AccessDenied", "UnauthorizedException"}:
            hint = "Run `thingflash doctor` to check and grant the permissions ThingFlash needs."
        raise IoTError(f"{action} failed: [{code}] {message}", hint=hint) from exc
    except BotoCoreError as exc:
        raise IoTError(f"{action} failed: {exc}") from exc


def client(session: boto3.session.Session) -> Any:
    return make_client("iot", session=session)


def _code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", ""))


def _tags(prefix: str) -> list[dict[str, str]]:
    return [{"Key": PROJECT_TAG, "Value": prefix}]


# --- endpoint & rules ----------------------------------------------------------


def describe_endpoint(session: boto3.session.Session) -> str:
    with aws_errors("DescribeEndpoint"):
        resp = client(session).describe_endpoint(endpointType="iot:Data-ATS")
    return str(resp["endpointAddress"])


def list_topic_rule_patterns(session: boto3.session.Session) -> dict[str, str]:
    iot = client(session)
    rules: dict[str, str] = {}
    with aws_errors("ListTopicRules"):
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"maxResults": 250}
            if token:
                kwargs["nextToken"] = token
            resp = iot.list_topic_rules(**kwargs)
            for rule in resp.get("rules", []):
                rules[rule["ruleName"]] = rule.get("topicPattern", "")
            token = resp.get("nextToken")
            if not token:
                break
    return rules


# --- ownership -----------------------------------------------------------------
#
# AWS IoT ARNs are derived from names, so a same-named resource created by
# someone else is indistinguishable by ARN. Ownership is therefore proven by the
# creation-unique ID AWS returned when ThingFlash created the resource (thing
# type ID, thing group ID, policy creation date, thing ID, certificate ID),
# recorded in local state, plus the project marker. Every adopt/update/delete
# verifies both first and fails closed: nothing is changed unless they match.


@dataclass(frozen=True)
class Created:
    arn: str
    resource_id: str


def _owned_or_raise(
    kind: str, name: str, prefix: str, *, live_id: str, recorded_id: str | None, marker_ok: bool
) -> None:
    if not recorded_id:
        raise OwnershipError(
            f"{kind} {name!r} already exists in AWS but this project's local state has no "
            "record of creating it. Refusing to adopt, change or delete it.",
            hint="Another project or person may use this name. Pick a new metadata.prefix "
            "(it must be unique), or remove the resource yourself if you know it is unused.",
        )
    if live_id != recorded_id or not marker_ok:
        raise OwnershipError(
            f"{kind} {name!r} in AWS is not the one this project created "
            f"(recorded id {recorded_id}, found {live_id or 'none'}). Refusing to touch it.",
            hint="It was deleted and re-created outside ThingFlash, or local state is stale.",
        )


def _raise_if_raced(exc: ClientError, kind: str, name: str) -> None:
    if _code(exc) == "ResourceAlreadyExistsException":
        raise OwnershipError(
            f"{kind} {name!r} was created by someone else while ThingFlash was creating it. "
            "Refusing to adopt it."
        ) from exc


def _description(prefix: str) -> str:
    return f"ThingFlash project {prefix}"


# --- thing types -----------------------------------------------------------------


def ensure_thing_type(
    session: boto3.session.Session, name: str, prefix: str, *, recorded_id: str | None
) -> Created:
    iot = client(session)
    with aws_errors(f"CreateThingType {name}"):
        desc = _describe_or_none(lambda: iot.describe_thing_type(thingTypeName=name))
        if desc is not None:
            _check_thing_type(desc, name, prefix, recorded_id)
            if desc.get("thingTypeMetadata", {}).get("deprecated"):
                iot.deprecate_thing_type(thingTypeName=name, undoDeprecate=True)
            return Created(str(desc["thingTypeArn"]), str(desc["thingTypeId"]))
        try:
            resp = iot.create_thing_type(
                thingTypeName=name,
                thingTypeProperties={"thingTypeDescription": _description(prefix)},
                tags=_tags(prefix),
            )
        except ClientError as exc:
            _raise_if_raced(exc, "Thing type", name)
            raise
        type_id = (
            resp.get("thingTypeId") or iot.describe_thing_type(thingTypeName=name)["thingTypeId"]
        )
        return Created(str(resp["thingTypeArn"]), str(type_id))


def delete_thing_type(
    session: boto3.session.Session, name: str, prefix: str, *, recorded_id: str | None
) -> bool:
    iot = client(session)
    with aws_errors(f"DeleteThingType {name}"):
        try:
            desc = iot.describe_thing_type(thingTypeName=name)
        except ClientError as exc:
            if _code(exc) == "ResourceNotFoundException":
                return True
            raise
        _check_thing_type(desc, name, prefix, recorded_id)
        if not desc.get("thingTypeMetadata", {}).get("deprecated"):
            iot.deprecate_thing_type(thingTypeName=name)
        try:
            iot.delete_thing_type(thingTypeName=name)
        except ClientError as exc:
            if _code(exc) == "InvalidRequestException":
                return False  # deprecated less than 5 minutes ago
            raise
    return True


def _check_thing_type(desc: Any, name: str, prefix: str, recorded_id: str | None) -> None:
    description = desc.get("thingTypeProperties", {}).get("thingTypeDescription")
    _owned_or_raise(
        "Thing type",
        name,
        prefix,
        live_id=str(desc.get("thingTypeId", "")),
        recorded_id=recorded_id,
        marker_ok=description == _description(prefix),
    )


# --- thing groups ----------------------------------------------------------------


def ensure_thing_group(
    session: boto3.session.Session, name: str, prefix: str, *, recorded_id: str | None
) -> Created:
    iot = client(session)
    with aws_errors(f"CreateThingGroup {name}"):
        desc = _describe_or_none(lambda: iot.describe_thing_group(thingGroupName=name))
        if desc is not None:
            _check_thing_group(desc, name, prefix, recorded_id)
            return Created(str(desc["thingGroupArn"]), str(desc["thingGroupId"]))
        try:
            resp = iot.create_thing_group(
                thingGroupName=name,
                thingGroupProperties={
                    "thingGroupDescription": _description(prefix),
                    "attributePayload": {"attributes": {PROJECT_ATTRIBUTE: prefix}},
                },
                tags=_tags(prefix),
            )
        except ClientError as exc:
            _raise_if_raced(exc, "Thing group", name)
            raise
    return Created(str(resp["thingGroupArn"]), str(resp["thingGroupId"]))


def delete_thing_group(
    session: boto3.session.Session, name: str, prefix: str, *, recorded_id: str | None
) -> None:
    iot = client(session)
    with aws_errors(f"DeleteThingGroup {name}"):
        try:
            desc = iot.describe_thing_group(thingGroupName=name)
        except ClientError as exc:
            if _code(exc) == "ResourceNotFoundException":
                return
            raise
        _check_thing_group(desc, name, prefix, recorded_id)
        iot.delete_thing_group(thingGroupName=name, **_expected_version(desc))


def _check_thing_group(desc: Any, name: str, prefix: str, recorded_id: str | None) -> None:
    attrs = desc.get("thingGroupProperties", {}).get("attributePayload", {}).get("attributes", {})
    _owned_or_raise(
        "Thing group",
        name,
        prefix,
        live_id=str(desc.get("thingGroupId", "")),
        recorded_id=recorded_id,
        marker_ok=attrs.get(PROJECT_ATTRIBUTE) == prefix,
    )


# --- policy ----------------------------------------------------------------------


def _policy_id(policy: Any) -> str:
    created = policy.get("creationDate")
    if created is None:
        return ""
    return created.isoformat() if hasattr(created, "isoformat") else str(created)


def ensure_policy(
    session: boto3.session.Session,
    name: str,
    document: dict[str, object],
    prefix: str,
    *,
    recorded_id: str | None,
) -> Created:
    iot = client(session)
    body = json.dumps(document)
    with aws_errors(f"CreatePolicy {name}"):
        current = _describe_or_none(lambda: iot.get_policy(policyName=name))
        if current is None:
            try:
                resp = iot.create_policy(policyName=name, policyDocument=body, tags=_tags(prefix))
            except ClientError as exc:
                _raise_if_raced(exc, "Policy", name)
                raise
            return Created(str(resp["policyArn"]), _policy_id(iot.get_policy(policyName=name)))
        _owned_or_raise(
            "Policy",
            name,
            prefix,
            live_id=_policy_id(current),
            recorded_id=recorded_id,
            marker_ok=True,
        )
        if json.loads(current["policyDocument"]) != document:
            versions = iot.list_policy_versions(policyName=name).get("policyVersions", [])
            if len(versions) >= _MAX_POLICY_VERSIONS:
                oldest = min(
                    (v for v in versions if not v.get("isDefaultVersion")),
                    key=lambda v: int(v["versionId"]),
                )
                iot.delete_policy_version(policyName=name, policyVersionId=oldest["versionId"])
            iot.create_policy_version(policyName=name, policyDocument=body, setAsDefault=True)
        return Created(str(current["policyArn"]), _policy_id(current))


def delete_policy(
    session: boto3.session.Session, name: str, prefix: str, *, recorded_id: str | None
) -> None:
    iot = client(session)
    with aws_errors(f"DeletePolicy {name}"):
        try:
            current = iot.get_policy(policyName=name)
        except ClientError as exc:
            if _code(exc) == "ResourceNotFoundException":
                return
            raise
        _owned_or_raise(
            "Policy",
            name,
            prefix,
            live_id=_policy_id(current),
            recorded_id=recorded_id,
            marker_ok=True,
        )
        targets = iot.list_targets_for_policy(policyName=name).get("targets", [])
        if targets:
            raise OwnershipError(
                f"Policy {name!r} is still attached to {len(targets)} certificate(s) that "
                "this project does not track. Refusing to delete it.",
                hint="Detach it from those certificates first if they are yours.",
            )
        versions = iot.list_policy_versions(policyName=name).get("policyVersions", [])
        for version in versions:
            if not version.get("isDefaultVersion"):
                iot.delete_policy_version(policyName=name, policyVersionId=version["versionId"])
        iot.delete_policy(policyName=name)


# --- things & certificates -------------------------------------------------------


def create_thing(
    session: boto3.session.Session, name: str, thing_type: str, prefix: str
) -> Created:
    iot = client(session)
    with aws_errors(f"CreateThing {name}"):
        if _describe_or_none(lambda: iot.describe_thing(thingName=name)) is not None:
            raise OwnershipError(
                f"Thing {name!r} already exists in AWS and is not in this project's "
                "registry. Refusing to adopt it.",
                hint="Choose another device name.",
            )
        try:
            resp = iot.create_thing(
                thingName=name,
                thingTypeName=thing_type,
                attributePayload={"attributes": {PROJECT_ATTRIBUTE: prefix}},
            )
        except ClientError as exc:
            _raise_if_raced(exc, "Thing", name)
            raise
    return Created(str(resp["thingArn"]), str(resp["thingId"]))


def add_to_group(session: boto3.session.Session, thing: str, group: str) -> None:
    with aws_errors(f"AddThingToThingGroup {thing} -> {group}"):
        client(session).add_thing_to_thing_group(thingGroupName=group, thingName=thing)


def create_certificate(session: boto3.session.Session) -> DeviceCredentials:
    with aws_errors("CreateKeysAndCertificate"):
        resp = client(session).create_keys_and_certificate(setAsActive=True)
    return DeviceCredentials(
        certificate_id=resp["certificateId"],
        certificate_arn=resp["certificateArn"],
        certificate_pem=resp["certificatePem"],
        private_key=resp["keyPair"]["PrivateKey"],
        public_key=resp["keyPair"]["PublicKey"],
    )


def attach_certificate(
    session: boto3.session.Session, thing: str, certificate_arn: str, policy: str
) -> None:
    iot = client(session)
    with aws_errors(f"Attach certificate to {thing}"):
        iot.attach_policy(policyName=policy, target=certificate_arn)
        # EXCLUSIVE_THING: AWS refuses to attach this certificate to any other thing,
        # so it can only ever connect as this one device.
        iot.attach_thing_principal(
            thingName=thing, principal=certificate_arn, thingPrincipalType=EXCLUSIVE_THING
        )


def delete_device(
    session: boto3.session.Session,
    thing: str,
    prefix: str,
    *,
    thing_id: str | None,
    certificate_id: str | None,
    certificate_arn: str | None,
    policy: str,
    groups: list[str],
) -> None:
    iot = client(session)
    with aws_errors(f"Delete device {thing}"):
        desc = _describe_or_none(lambda: iot.describe_thing(thingName=thing))
        if desc is not None:
            _owned_or_raise(
                "Thing",
                thing,
                prefix,
                live_id=str(desc.get("thingId", "")),
                recorded_id=thing_id,
                marker_ok=desc.get("attributes", {}).get(PROJECT_ATTRIBUTE) == prefix,
            )
        cert = None
        if certificate_id:
            cert = _describe_or_none(lambda: iot.describe_certificate(certificateId=certificate_id))
        if cert is not None:
            _check_certificate(iot, cert, thing, certificate_arn, policy)

        # --- verified; now change things --------------------------------------------
        if cert is not None and certificate_arn:
            _ignore_missing(lambda: iot.detach_policy(policyName=policy, target=certificate_arn))
            if desc is not None:
                _ignore_missing(
                    lambda: iot.detach_thing_principal(thingName=thing, principal=certificate_arn)
                )
            _ignore_missing(
                lambda: iot.update_certificate(certificateId=certificate_id, newStatus="INACTIVE")
            )
            _delete_certificate_when_detached(iot, str(certificate_id))
        if desc is not None:
            for group in groups:
                _ignore_missing(
                    lambda g=group: iot.remove_thing_from_thing_group(
                        thingGroupName=g, thingName=thing
                    )
                )
            iot.delete_thing(thingName=thing, **_expected_version(desc))


def _check_certificate(
    iot: Any, cert: Any, thing: str, certificate_arn: str | None, policy: str
) -> None:
    info = cert.get("certificateDescription", {})
    arn = info.get("certificateArn")
    if not certificate_arn or arn != certificate_arn:
        raise OwnershipError(
            f"Certificate {info.get('certificateId')} does not match the recorded ARN. "
            "Refusing to revoke it."
        )
    things = set(iot.list_principal_things(principal=arn).get("things", []))
    if not things <= {thing}:
        raise OwnershipError(
            f"Certificate {info.get('certificateId')} is also attached to "
            f"{', '.join(sorted(things - {thing}))}. Refusing to revoke it."
        )
    policies = {p["policyName"] for p in iot.list_attached_policies(target=arn).get("policies", [])}
    if not policies <= {policy}:
        raise OwnershipError(
            f"Certificate {info.get('certificateId')} has other policies attached "
            f"({', '.join(sorted(policies - {policy}))}). Refusing to revoke it."
        )


def _expected_version(desc: Any) -> dict[str, int]:
    # Optimistic locking: AWS rejects the delete if the resource changed since we checked it.
    version = desc.get("version")
    return {"expectedVersion": int(version)} if version is not None else {}


def _describe_or_none(call: Any) -> Any:
    try:
        return call()
    except ClientError as exc:
        if _code(exc) == "ResourceNotFoundException":
            return None
        raise


def _ignore_missing(call: Any) -> None:
    try:
        call()
    except ClientError as exc:
        if _code(exc) != "ResourceNotFoundException":
            raise


def _delete_certificate_when_detached(iot: Any, certificate_id: str) -> None:
    # Detaching a principal is eventually consistent; deletion can fail briefly.
    for attempt in range(_CERT_DELETE_RETRIES):
        try:
            iot.delete_certificate(certificateId=certificate_id)
            return
        except ClientError as exc:
            code = _code(exc)
            if code == "ResourceNotFoundException":
                return
            retryable = {"DeleteConflictException", "CertificateStateException"}
            if code not in retryable or attempt == _CERT_DELETE_RETRIES - 1:
                raise
            time.sleep(_CERT_DELETE_WAIT_S)


def publish(session: boto3.session.Session, endpoint: str, topic: str, payload: bytes) -> None:
    data = session.client("iot-data", endpoint_url=f"https://{endpoint}")
    with aws_errors(f"Publish {topic}"):
        data.publish(topic=topic, qos=1, payload=payload)
