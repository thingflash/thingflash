"""Cross-thing and cross-project isolation of the generated device policy (local only)."""

import pytest
from iot_policy_sim import Connection, allowed

from thingflash.core import naming

REGION, ACCOUNT = "ap-northeast-1", "111122223333"
ARN = f"arn:aws:iot:{REGION}:{ACCOUNT}"
P = "tf-greenhouse-a1b2c3"
Q = "tf-other-ffffff"  # another ThingFlash project in the same account
TOPICS = {
    "telemetry": "devices/{thingName}/telemetry",
    "status": "devices/{thingName}/status",
    "commands": "devices/{thingName}/commands",
}
A, B = f"{P}-sensor-01", f"{P}-sensor-02"
QX = f"{Q}-sensor-01"
PROD = "NF260601DFF3A2"


def policy(prefix: str = P) -> dict[str, object]:
    return naming.device_policy_document(
        prefix, TOPICS, region=REGION, account=ACCOUNT, subscribe=["commands"]
    )


def topic(prefix: str, thing: str, key: str) -> str:
    return f"{ARN}:topic/{prefix}/devices/{thing}/{key}"


def tfilter(value: str) -> str:
    return f"{ARN}:topicfilter/{value}"


AS_A = Connection(client_id=A, attached_thing=A)


def test_exact_policy_document() -> None:
    """The complete grant, reviewed: client IDs, topics and actions."""
    v = "${iot:Connection.Thing.ThingName}"
    assert policy() == {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "ConnectAsOwnThing",
                "Effect": "Allow",
                "Action": "iot:Connect",
                "Resource": f"{ARN}:client/{v}",
                "Condition": {"Bool": {"iot:Connection.Thing.IsAttached": "true"}},
            },
            {
                "Sid": "PublishOwnTopics",
                "Effect": "Allow",
                "Action": "iot:Publish",
                "Resource": [
                    f"{ARN}:topic/{P}/devices/{v}/telemetry",
                    f"{ARN}:topic/{P}/devices/{v}/status",
                ],
            },
            {
                "Sid": "SubscribeOwnTopics",
                "Effect": "Allow",
                "Action": "iot:Subscribe",
                "Resource": [f"{ARN}:topicfilter/{P}/devices/{v}/commands"],
            },
            {
                "Sid": "ReceiveOwnTopics",
                "Effect": "Allow",
                "Action": "iot:Receive",
                "Resource": [f"{ARN}:topic/{P}/devices/{v}/commands"],
            },
        ],
    }


@pytest.mark.parametrize(
    ("conn", "ok"),
    [
        (AS_A, True),
        (Connection(client_id=B, attached_thing=A), False),  # A's cert, B's client ID
        (Connection(client_id=PROD, attached_thing=A), False),  # take over a running device
        (Connection(client_id=A, attached_thing=None), False),  # cert not attached
        (Connection(client_id="random-client", attached_thing=A), False),
    ],
)
def test_connect_only_as_own_thing(conn: Connection, ok: bool) -> None:
    assert allowed(policy(), conn, "iot:Connect", f"{ARN}:client/{conn.client_id}") is ok


@pytest.mark.parametrize(
    ("action", "resource", "ok"),
    [
        # own topics, in the right direction only
        ("iot:Publish", topic(P, A, "telemetry"), True),
        ("iot:Publish", topic(P, A, "status"), True),
        ("iot:Subscribe", tfilter(f"{P}/devices/{A}/commands"), True),
        ("iot:Receive", topic(P, A, "commands"), True),
        ("iot:Publish", topic(P, A, "commands"), False),
        ("iot:Subscribe", tfilter(f"{P}/devices/{A}/telemetry"), False),
        ("iot:Receive", topic(P, A, "telemetry"), False),
        # cross-thing (same project)
        ("iot:Publish", topic(P, B, "telemetry"), False),
        ("iot:Subscribe", tfilter(f"{P}/devices/{B}/commands"), False),
        ("iot:Receive", topic(P, B, "commands"), False),
        # cross-project
        ("iot:Publish", topic(Q, QX, "telemetry"), False),
        ("iot:Publish", topic(Q, A, "telemetry"), False),
        ("iot:Subscribe", tfilter(f"{Q}/devices/{A}/commands"), False),
        # wildcard subscriptions are literal in the policy, so they do not match
        ("iot:Subscribe", tfilter(f"{P}/devices/+/commands"), False),
        ("iot:Subscribe", tfilter(f"{P}/#"), False),
        ("iot:Subscribe", tfilter("#"), False),
        # running fleet's topics and rules in the real account
        ("iot:Publish", f"{ARN}:topic/nanofarm/{A}/pub/snapshot", False),
        ("iot:Publish", f"{ARN}:topic/robot/{A}/pub/monitor/x", False),
        ("iot:Publish", f"{ARN}:topic/{P}/{A}/pub/alarm", False),
        ("iot:Publish", f"{ARN}:topic/$aws/things/{A}/shadow/update", False),
        # anything else
        ("iot:RetainPublish", topic(P, A, "telemetry"), False),
        ("iot:UpdateThingShadow", f"{ARN}:thing/{A}", False),
        ("iot:GetRetainedMessage", topic(P, A, "commands"), False),
    ],
)
def test_topic_access(action: str, resource: str, ok: bool) -> None:
    assert allowed(policy(), AS_A, action, resource) is ok


def test_other_project_device_cannot_reach_this_projects_devices() -> None:
    """Even if a foreign project's certificate somehow carried this policy."""
    q_device = Connection(client_id=QX, attached_thing=QX)
    for thing in (A, B):
        for key in TOPICS:
            assert not allowed(policy(), q_device, "iot:Publish", topic(P, thing, key))
            assert not allowed(policy(), q_device, "iot:Receive", topic(P, thing, key))
            subscribe = tfilter(f"{P}/devices/{thing}/{key}")
            assert not allowed(policy(), q_device, "iot:Subscribe", subscribe)


def test_project_policies_never_overlap() -> None:
    for key in TOPICS:
        assert not allowed(policy(Q), AS_A, "iot:Publish", topic(P, A, key))
