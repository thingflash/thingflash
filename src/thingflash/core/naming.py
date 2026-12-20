from __future__ import annotations

import hashlib
import json
import re
import secrets

from thingflash.core.errors import ValidationError

PROJECT_ATTRIBUTE = "thingflash-project"
PROJECT_TAG = "thingflash:project"
THING_NAME_VAR = "{thingName}"
POLICY_THING_VAR = "${iot:Connection.Thing.ThingName}"

PREFIX_RE = re.compile(r"^tf-[a-z0-9](?:[a-z0-9-]{0,34}[a-z0-9])?$")
DEVICE_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_SLUG_MAX = 20
_WILDCARDS = ("+", "#", "*")


def generate_prefix(project_name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", project_name.lower()).strip("-")[:_SLUG_MAX].strip("-")
    return f"tf-{slug or 'project'}-{secrets.token_hex(3)}"


def validate_prefix(prefix: str) -> str:
    if not PREFIX_RE.match(prefix):
        raise ValidationError(
            f"Invalid project prefix: {prefix!r}",
            code="INVALID_PREFIX",
            hint="Use 'tf-' + lowercase letters, digits or '-', e.g. tf-greenhouse-a1b2c3.",
        )
    return prefix


def validate_device_name(name: str) -> str:
    if not DEVICE_NAME_RE.match(name):
        raise ValidationError(
            f"Invalid device name: {name!r}",
            code="INVALID_NAME",
            hint="Use 1-64 characters from a-z, A-Z, 0-9, underscore or hyphen.",
        )
    return name


# --- resource names ----------------------------------------------------------


def thing_type_name(prefix: str, thing_type: str) -> str:
    return f"{prefix}-{thing_type}"


def thing_group_name(prefix: str, group: str) -> str:
    return f"{prefix}-{group}"


def policy_name(prefix: str) -> str:
    return f"{prefix}-device-policy"


def thing_name(prefix: str, device: str) -> str:
    return f"{prefix}-{validate_device_name(device)}"


def owns(prefix: str, name: str) -> bool:
    return name.startswith(f"{prefix}-")


# --- topics ------------------------------------------------------------------


_MAX_TOPIC_SLASHES = 7  # AWS IoT limit on forward slashes in a topic


def topic_template(prefix: str, template: str) -> str:
    raw = template
    template = template.strip().lstrip("/")

    def bad(reason: str, hint: str) -> ValidationError:
        return ValidationError(
            f"Invalid MQTT topic template {raw!r}: {reason}", code="INVALID_TOPIC", hint=hint
        )

    if not template or template.startswith("$"):
        raise bad("empty or starts with '$'", "Topics starting with '$' are reserved by AWS.")
    if any(w in template for w in _WILDCARDS):
        raise bad(
            "contains a wildcard",
            "Use {thingName} instead of +, # or * so each device only gets its own topics.",
        )
    levels = template.split("/")
    if levels.count(THING_NAME_VAR) != 1:
        raise bad(
            "must contain {thingName} as one whole level, exactly once",
            "Example: devices/{thingName}/telemetry. A topic without {thingName} would be "
            "shared by every device of the project.",
        )
    for level in levels:
        if not level:
            raise bad("has an empty level ('//' or trailing '/')", "Remove the extra '/'.")
        if level != THING_NAME_VAR and ("{" in level or "}" in level):
            raise bad(f"level {level!r} has braces", "Only a whole {thingName} level is allowed.")
        if level != THING_NAME_VAR and owns(prefix, level):
            raise bad(
                f"level {level!r} starts with the project prefix and could equal a thing name",
                "Use a different literal level.",
            )
    if len(levels) > _MAX_TOPIC_SLASHES:  # prefix adds one more slash
        raise bad(f"has more than {_MAX_TOPIC_SLASHES} levels", "Use fewer topic levels.")
    return f"{prefix}/{template}"


def project_topics(prefix: str, templates: dict[str, str]) -> dict[str, str]:
    return {key: topic_template(prefix, value) for key, value in templates.items()}


def device_topics(prefix: str, templates: dict[str, str], thing: str) -> dict[str, str]:
    return {
        key: value.replace(THING_NAME_VAR, thing)
        for key, value in project_topics(prefix, templates).items()
    }


# --- device policy -----------------------------------------------------------


def split_topics(
    prefix: str, templates: dict[str, str], subscribe: list[str]
) -> tuple[list[str], list[str]]:
    topics = project_topics(prefix, templates)
    inbound = [t for k, t in topics.items() if k in subscribe]
    outbound = [t for k, t in topics.items() if k not in subscribe]
    return outbound, inbound


def device_policy_document(
    prefix: str,
    templates: dict[str, str],
    *,
    region: str,
    account: str,
    subscribe: list[str] | None = None,
) -> dict[str, object]:
    arn = f"arn:aws:iot:{region}:{account}"
    outbound, inbound = split_topics(
        prefix, templates, ["commands"] if subscribe is None else subscribe
    )

    def bind(topic: str) -> str:
        return topic.replace(THING_NAME_VAR, POLICY_THING_VAR)

    statements: list[dict[str, object]] = [
        {
            "Sid": "ConnectAsOwnThing",
            "Effect": "Allow",
            "Action": "iot:Connect",
            "Resource": f"{arn}:client/{POLICY_THING_VAR}",
            "Condition": {"Bool": {"iot:Connection.Thing.IsAttached": "true"}},
        }
    ]
    if outbound:
        statements.append(
            {
                "Sid": "PublishOwnTopics",
                "Effect": "Allow",
                "Action": "iot:Publish",
                "Resource": [f"{arn}:topic/{bind(t)}" for t in outbound],
            }
        )
    if inbound:
        statements += [
            {
                "Sid": "SubscribeOwnTopics",
                "Effect": "Allow",
                "Action": "iot:Subscribe",
                "Resource": [f"{arn}:topicfilter/{bind(t)}" for t in inbound],
            },
            {
                "Sid": "ReceiveOwnTopics",
                "Effect": "Allow",
                "Action": "iot:Receive",
                "Resource": [f"{arn}:topic/{bind(t)}" for t in inbound],
            },
        ]
    return {"Version": "2012-10-17", "Statement": statements}


def policy_fingerprint(
    prefix: str, templates: dict[str, str], subscribe: list[str] | None = None
) -> str:
    doc = device_policy_document(
        prefix, templates, region="REGION", account="ACCOUNT", subscribe=subscribe
    )
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:16]


# --- topic rule overlap ------------------------------------------------------


def filter_matches_template(topic_filter: str, template: str, prefix: str) -> bool:
    if topic_filter.startswith("$"):
        return False
    f_levels = topic_filter.split("/")
    t_levels = template.split("/")
    for i, f in enumerate(f_levels):
        if f == "#":
            return True
        if i >= len(t_levels):
            return False
        t = t_levels[i]
        if f == "+":
            continue
        if t == THING_NAME_VAR:
            if not owns(prefix, f):
                return False
        elif THING_NAME_VAR in t:
            pattern = re.escape(t).replace(re.escape(THING_NAME_VAR), f"{re.escape(prefix)}-.+")
            if not re.fullmatch(pattern, f):
                return False
        elif f != t:
            return False
    return len(f_levels) == len(t_levels)
