"""A tiny, deliberately conservative evaluator for ThingFlash's own IoT policies.

It models only what ThingFlash's generated policy uses, as documented by AWS IoT:

* ``${iot:Connection.Thing.ThingName}`` resolves only when the client ID equals
  the name of a thing attached to the connecting certificate; otherwise the
  statement does not apply;
* ``iot:Connection.Thing.IsAttached`` Bool condition;
* ``*`` / ``?`` wildcards in resource ARNs (MQTT ``+``/``#`` are literal there);
* implicit deny; no Deny statements are generated, so none are modelled.

It is a test oracle for regressions, not a replacement for AWS's evaluator.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

THING_VAR = "${iot:Connection.Thing.ThingName}"


@dataclass(frozen=True)
class Connection:
    client_id: str
    attached_thing: str | None  # thing the certificate is (exclusively) attached to


def _matches(pattern: str, value: str) -> bool:
    regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, value) is not None


def allowed(doc: dict[str, object], conn: Connection, action: str, resource: str) -> bool:
    thing = conn.client_id if conn.attached_thing == conn.client_id else None
    for st in doc["Statement"]:  # type: ignore[attr-defined]
        if st.get("Effect") != "Allow":
            continue
        actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
        if action not in actions:
            continue
        cond = st.get("Condition", {}).get("Bool", {})
        attached = cond.get("iot:Connection.Thing.IsAttached")
        if attached is not None and attached != ("true" if thing else "false"):
            continue
        resources = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
        for pattern in resources:
            if THING_VAR in pattern:
                if thing is None:
                    continue  # unresolvable variable: statement does not match
                pattern = pattern.replace(THING_VAR, thing)
            if _matches(pattern, resource):
                return True
    return False
