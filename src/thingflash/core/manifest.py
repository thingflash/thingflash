from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel

from thingflash.core.constants import ENVIRONMENTS, MANIFEST_FILENAME
from thingflash.core.errors import ManifestValidationError, ThingFlashError
from thingflash.core.naming import PREFIX_RE

API_VERSION = "thingflash.com/v1"
KIND = "IoTProject"
RESERVED_SECTIONS = ("provisioning", "jobs", "schedules")

_REGION_RE = re.compile(r"^[a-z]{2}-[a-z]+-\d$")


class _Base(BaseModel):
    # Manifest keys are camelCase, so every field is read under its camelCase alias.
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel)


class Metadata(_Base):
    name: str
    environment: str = "development"
    # Unique per project; prefixes every AWS resource name and MQTT topic.
    prefix: str | None = None

    @field_validator("prefix")
    @classmethod
    def _check_prefix(cls, value: str | None) -> str | None:
        if value is not None and not PREFIX_RE.match(value):
            raise ValueError("must look like tf-<name>-<id>, e.g. tf-greenhouse-a1b2c3")
        return value

    @field_validator("environment")
    @classmethod
    def _check_environment(cls, value: str) -> str:
        if value not in ENVIRONMENTS:
            raise ValueError(f"must be one of {', '.join(ENVIRONMENTS)}")
        return value


class AWS(_Base):
    region: str
    profile: str = "default"

    @field_validator("region")
    @classmethod
    def _check_region(cls, value: str) -> str:
        if not _REGION_RE.match(value):
            raise ValueError("must be an AWS region id, e.g. us-east-1")
        return value


class Policies(_Base):
    mode: str = "least-privilege"


class Fleet(_Base):
    thing_type: str
    groups: list[str] = Field(default_factory=lambda: ["default"])
    policies: Policies = Field(default_factory=Policies)


class MQTT(_Base):
    topics: dict[str, str] = Field(default_factory=dict)
    # Topic keys the device subscribes to (cloud -> device). Every other topic is
    # publish-only for the device (device -> cloud).
    subscribe: list[str] = Field(default_factory=lambda: ["commands"])

    @model_validator(mode="after")
    def _check_subscribe(self) -> MQTT:
        unknown = [k for k in self.subscribe if k not in self.topics]
        if unknown and self.subscribe != ["commands"]:
            raise ValueError(f"subscribe lists unknown topic keys: {', '.join(unknown)}")
        return self


class Manifest(_Base):
    api_version: str
    kind: str
    metadata: Metadata
    aws: AWS
    fleet: Fleet
    mqtt: MQTT = Field(default_factory=MQTT)

    @model_validator(mode="after")
    def _check_device_isolation(self) -> Manifest:
        # Fail closed at validation time, before plan/apply can reach AWS.
        if self.fleet.policies.mode != "least-privilege":
            raise ValueError("fleet.policies.mode: only 'least-privilege' is supported")
        if self.metadata.prefix is not None:
            from thingflash.core import naming

            try:
                naming.project_topics(self.metadata.prefix, self.mqtt.topics)
            except ThingFlashError as exc:
                raise ValueError(f"mqtt.topics: {exc.message}") from exc
        return self

    @property
    def prefix(self) -> str:
        if self.metadata.prefix is None:
            from thingflash.core.naming import generate_prefix

            raise ManifestValidationError(
                "metadata.prefix is missing. ThingFlash needs a unique prefix per project "
                "to keep its resources and MQTT topics apart from other devices.",
                code="MANIFEST_NO_PREFIX",
                hint=f"Add `prefix: {generate_prefix(self.metadata.name)}` under metadata.",
            )
        return self.metadata.prefix

    @field_validator("api_version")
    @classmethod
    def _check_api_version(cls, value: str) -> str:
        if value != API_VERSION:
            raise ValueError(f"unsupported apiVersion, expected {API_VERSION}")
        return value

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, value: str) -> str:
        if value != KIND:
            raise ValueError(f"unsupported kind, expected {KIND}")
        return value


def load_manifest(path: Path | None = None) -> Manifest:
    path = path or Path(MANIFEST_FILENAME)
    if not path.exists():
        raise ManifestValidationError(
            f"No manifest found at {path}.",
            code="NO_MANIFEST",
            hint="Run `thingflash init` to create one.",
        )

    try:
        raw = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        raise ManifestValidationError(
            f"Could not parse {path}: {exc}",
            code="MANIFEST_PARSE_ERROR",
            hint="Check the YAML syntax.",
        ) from exc

    if not isinstance(raw, dict):
        raise ManifestValidationError(
            f"{path} must contain a YAML mapping.",
            code="MANIFEST_INVALID",
        )

    for section in RESERVED_SECTIONS:
        if section in raw:
            raise ManifestValidationError(
                f"The '{section}' section is supported in a future release.",
                code="MANIFEST_RESERVED_SECTION",
                hint="Remove it for now.",
            )

    try:
        return Manifest(**raw)
    except ValidationError as exc:
        raise ManifestValidationError(
            f"{path} is invalid:\n{_format_errors(exc)}",
            code="MANIFEST_INVALID",
            hint="See docs/manifest-reference.md for the schema.",
        ) from exc


def _format_errors(exc: ValidationError) -> str:
    lines = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "(root)"
        lines.append(f"  - {loc}: {err['msg']}")
    return "\n".join(lines)
