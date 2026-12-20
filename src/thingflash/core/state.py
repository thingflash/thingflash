from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from thingflash.core.constants import APPLIED_FILENAME, STATE_DIRNAME
from thingflash.core.errors import ThingFlashError
from thingflash.core.planner import Resource

STATE_VERSION = 2


class StateMismatchError(ThingFlashError):
    code = "STATE_MISMATCH"


@dataclass(frozen=True)
class Binding:
    account: str
    region: str
    prefix: str


@dataclass
class ProjectState:
    binding: Binding | None = None
    resources: list[Resource] = field(default_factory=list)
    legacy: bool = False  # pre-v2 file: no binding and no resource IDs, so nothing is "owned"


def _applied_path(root: Path) -> Path:
    return root / STATE_DIRNAME / APPLIED_FILENAME


def _resource(item: dict[str, Any], *, legacy: bool) -> Resource:
    return Resource(
        type=item["type"],
        name=item["name"],
        arn=item.get("arn", ""),
        fingerprint=item.get("fingerprint", ""),
        status=item.get("status", ""),
        resource_id="" if legacy else item.get("resource_id", ""),
    )


def load_state(root: Path | None = None) -> ProjectState:
    path = _applied_path(root or Path.cwd())
    if not path.exists():
        return ProjectState()
    raw = json.loads(path.read_text())
    if isinstance(raw, list):  # v1: written by the old local-only `apply`
        return ProjectState(resources=[_resource(i, legacy=True) for i in raw], legacy=True)
    binding = raw.get("binding")
    return ProjectState(
        binding=Binding(**binding) if binding else None,
        resources=[_resource(i, legacy=False) for i in raw.get("resources", [])],
    )


def save_state(
    resources: list[Resource], binding: Binding | None, root: Path | None = None
) -> None:
    path = _applied_path(root or Path.cwd())
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": STATE_VERSION,
        "binding": (
            {"account": binding.account, "region": binding.region, "prefix": binding.prefix}
            if binding and resources
            else None
        ),
        "resources": [
            {
                "type": r.type,
                "name": r.name,
                "arn": r.arn,
                "resource_id": r.resource_id,
                "fingerprint": r.fingerprint,
                "status": r.status,
            }
            for r in resources
        ],
    }
    path.write_text(json.dumps(payload, indent=2))


def load_applied(root: Path | None = None) -> list[Resource]:
    return load_state(root).resources


def check_binding(st: ProjectState, *, account: str, region: str, prefix: str) -> None:
    b = st.binding
    if b is None:
        return
    for what, recorded, now in (
        ("AWS account", b.account, account),
        ("region", b.region, region),
        ("project prefix", b.prefix, prefix),
    ):
        if recorded != now:
            raise StateMismatchError(
                f"Local state was created for {what} {recorded}, but this command targets "
                f"{now}. Refusing to change AWS.",
                hint="Switch back to the original AWS profile/region, or restore "
                "metadata.prefix in thingflash.yaml.",
            )
