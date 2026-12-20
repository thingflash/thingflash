from __future__ import annotations

from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ProfileNotFound

from thingflash.core.errors import ThingFlashError

_CLIENT_CONFIG = Config(
    connect_timeout=3,
    read_timeout=5,
    retries={"max_attempts": 2, "mode": "standard"},
)


class AWSConfigError(ThingFlashError):
    code = "AWS_CONFIG_ERROR"


class AWSUnavailableError(ThingFlashError):
    code = "AWS_UNAVAILABLE"


class SimulateNotAllowedError(ThingFlashError):
    code = "AWS_SIMULATE_DENIED"


class IamWriteNotAllowedError(ThingFlashError):
    code = "AWS_IAM_WRITE_DENIED"


def build_session(
    *, profile: str | None = None, region: str | None = None
) -> boto3.session.Session:
    kwargs: dict[str, Any] = {}
    if profile and profile != "default":
        kwargs["profile_name"] = profile
    if region:
        kwargs["region_name"] = region
    try:
        return boto3.session.Session(**kwargs)
    except ProfileNotFound as exc:
        raise AWSConfigError(
            f"AWS profile '{profile}' not found.",
            hint="Check `aws configure list-profiles` or your manifest's aws.profile.",
        ) from exc


def make_client(
    service: str,
    *,
    session: boto3.session.Session | None = None,
    profile: str | None = None,
    region: str | None = None,
) -> Any:
    session = session or build_session(profile=profile, region=region)
    return session.client(service, config=_CLIENT_CONFIG)  # type: ignore[call-overload]
