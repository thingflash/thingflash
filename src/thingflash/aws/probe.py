"""Verify ThingFlash's permissions with cheap read-only calls the ThingFlash policy grants.

No iam:SimulatePrincipalPolicy needed: each probe asks for something harmless and
treats "not found" as proof the action itself is allowed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from thingflash.aws.session import (
    AWSSessionExpiredError,
    AWSUnavailableError,
    is_session_expired,
    make_client,
)

PROBE_NAME = "thingflash-permission-probe"
DENIED_CODES = frozenset(
    {"AccessDenied", "AccessDeniedException", "UnauthorizedException", "UnauthorizedOperation"}
)


@dataclass(frozen=True)
class Probe:
    action: str
    service: str
    call: Callable[[Any], object]
    # Error codes that still prove the action is allowed (e.g. the probe resource is missing).
    allowed_codes: frozenset[str] = frozenset()


PROBES: tuple[Probe, ...] = (
    Probe(
        "iot:DescribeEndpoint", "iot", lambda c: c.describe_endpoint(endpointType="iot:Data-ATS")
    ),
    Probe("iot:ListTopicRules", "iot", lambda c: c.list_topic_rules(maxResults=1)),
    Probe(
        "iot:DescribeThingType",
        "iot",
        lambda c: c.describe_thing_type(thingTypeName=PROBE_NAME),
        frozenset({"ResourceNotFoundException"}),
    ),
    Probe(
        "iam:GetRole",
        "iam",
        lambda c: c.get_role(RoleName=PROBE_NAME),
        frozenset({"NoSuchEntity"}),
    ),
    Probe(
        "cloudformation:DescribeStacks",
        "cloudformation",
        lambda c: c.describe_stacks(StackName=PROBE_NAME),
        frozenset({"ValidationError"}),  # "Stack ... does not exist"
    ),
)


@dataclass
class ProbeResult:
    allowed: list[str] = field(default_factory=list)
    denied: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.allowed) + len(self.denied)

    @property
    def ok(self) -> bool:
        return not self.denied and bool(self.allowed)

    @property
    def none_allowed(self) -> bool:
        return not self.allowed


def run_probes(session: boto3.session.Session, probes: tuple[Probe, ...] = PROBES) -> ProbeResult:
    """Raises AWSUnavailableError for anything that is not a clear allow/deny,
    and AWSSessionExpiredError when the credentials have expired.
    """
    result = ProbeResult()
    clients: dict[str, Any] = {}
    for probe in probes:
        client = clients.get(probe.service)
        if client is None:
            client = clients[probe.service] = make_client(probe.service, session=session)
        try:
            probe.call(client)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if is_session_expired(exc):
                raise AWSSessionExpiredError() from exc
            if code in DENIED_CODES:
                result.denied.append(probe.action)
            elif code in probe.allowed_codes:
                result.allowed.append(probe.action)
            else:
                raise AWSUnavailableError(
                    f"Could not check {probe.action}: [{code}] "
                    f"{exc.response.get('Error', {}).get('Message', '')}".rstrip(),
                    hint="Try again in a moment.",
                ) from exc
        except BotoCoreError as exc:
            if is_session_expired(exc):
                raise AWSSessionExpiredError() from exc
            raise AWSUnavailableError(
                f"Could not check {probe.action}: {exc}",
                hint="Check your network connection and try again.",
            ) from exc
        else:
            result.allowed.append(probe.action)
    return result
