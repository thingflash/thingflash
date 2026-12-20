from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from thingflash.core.constants import DEVICES_DIRNAME, REGISTRY_FILENAME, STATE_DIRNAME
from thingflash.core.errors import NotFoundError


@dataclass
class Thing:
    name: str  # short name the user typed, e.g. sensor-01
    thing_name: str = ""  # AWS thing name (prefixed), also the MQTT client ID
    thing_type: str | None = None
    thing_arn: str = ""
    thing_id: str = ""  # creation-unique ID AWS returned; proves this project created it
    certificate_id: str = ""
    certificate_arn: str = ""
    groups: list[str] = field(default_factory=list)
    files_dir: str = ""
    created_at: str = ""
    cert_expiry: str | None = None


def registry_path(root: Path | None = None) -> Path:
    return (root or Path.cwd()) / STATE_DIRNAME / REGISTRY_FILENAME


def device_dir(name: str, root: Path | None = None) -> Path:
    return (root or Path.cwd()) / STATE_DIRNAME / DEVICES_DIRNAME / name


def _load(root: Path | None) -> dict[str, Thing]:
    path = registry_path(root)
    if not path.exists():
        return {}
    raw = json.loads(path.read_text())
    return {name: Thing(**data) for name, data in raw.items()}


def _save(things: dict[str, Thing], root: Path | None) -> None:
    path = registry_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({n: asdict(t) for n, t in sorted(things.items())}, indent=2))


def list_things(root: Path | None = None) -> list[Thing]:
    things = _load(root)
    return [things[name] for name in sorted(things)]


def get_thing(name: str, root: Path | None = None) -> Thing:
    thing = _load(root).get(name)
    if thing is None:
        raise NotFoundError(
            f"Device {name!r} is not part of this project.",
            hint="Run `thingflash things list` to see this project's devices.",
        )
    return thing


def find_thing(name: str, root: Path | None = None) -> Thing | None:
    return _load(root).get(name)


def save_thing(thing: Thing, root: Path | None = None) -> None:
    things = _load(root)
    things[thing.name] = thing
    _save(things, root)


def remove_thing(name: str, root: Path | None = None) -> None:
    things = _load(root)
    things.pop(name, None)
    _save(things, root)
