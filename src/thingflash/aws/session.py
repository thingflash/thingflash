from __future__ import annotations

import shlex
from typing import Any

import boto3
import botocore.credentials
import botocore.exceptions
import botocore.session
from botocore.config import Config
from botocore.exceptions import ClientError, ProfileNotFound

from thingflash.core import awscli
from thingflash.core.errors import ThingFlashError

_CLIENT_CONFIG = Config(
    connect_timeout=3,
    read_timeout=5,
    retries={"max_attempts": 2, "mode": "standard"},
)

# `aws login` stores this key in the profile; boto3 >= 1.41 resolves it natively.
LOGIN_SESSION_KEY = "login_session"
CLI_LOGIN_METHOD = "login-via-aws-cli"


class AWSConfigError(ThingFlashError):
    code = "AWS_CONFIG_ERROR"


class AWSUnavailableError(ThingFlashError):
    code = "AWS_UNAVAILABLE"


SESSION_EXPIRED_MESSAGE = "AWS session expired — run `thingflash login`."

# Error codes AWS returns for expired or invalid temporary credentials.
EXPIRED_TOKEN_CODES = frozenset(
    {
        "ExpiredToken",
        "ExpiredTokenException",
        "InvalidClientTokenId",
        "UnrecognizedClientException",
        "InvalidToken",
    }
)
_EXPIRED_SDK_ERRORS: tuple[type[BaseException], ...] = tuple(
    cls
    for cls in (
        getattr(botocore.exceptions, name, None)
        for name in (
            "LoginRefreshRequired",
            "LoginTokenLoadError",
            "TokenRetrievalError",
            "SSOTokenLoadError",
            "UnauthorizedSSOTokenError",
            "CredentialRetrievalError",
        )
    )
    if isinstance(cls, type)
)


class AWSSessionExpiredError(ThingFlashError):
    code = "AWS_SESSION_EXPIRED"

    def __init__(self) -> None:
        super().__init__(SESSION_EXPIRED_MESSAGE)


def is_session_expired(exc: BaseException | None) -> bool:
    """True if `exc` (or anything it was raised from) is an expired/invalid-session error."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, (AWSSessionExpiredError, *_EXPIRED_SDK_ERRORS)):
            return True
        if isinstance(exc, ClientError):
            code = exc.response.get("Error", {}).get("Code", "")
            if code in EXPIRED_TOKEN_CODES:
                return True
        exc = exc.__cause__ or exc.__context__
    return False


class SimulateNotAllowedError(ThingFlashError):
    code = "AWS_SIMULATE_DENIED"


class IamWriteNotAllowedError(ThingFlashError):
    code = "AWS_IAM_WRITE_DENIED"


class _CliLoginProvider(botocore.credentials.ProcessProvider):
    """`credential_process` that asks the AWS CLI for the login session's credentials.

    Used only when the SDK cannot read `login_session` profiles itself. The CLI refreshes
    the session and prints short-lived credentials; nothing is written to disk by us.
    """

    METHOD = CLI_LOGIN_METHOD


def build_session(
    *, profile: str | None = None, region: str | None = None
) -> boto3.session.Session:
    kwargs: dict[str, Any] = {}
    if profile and profile != "default":
        kwargs["profile_name"] = profile
    if region:
        kwargs["region_name"] = region
    core = botocore.session.get_session()
    try:
        session = boto3.session.Session(botocore_session=core, **kwargs)
    except ProfileNotFound as exc:
        raise AWSConfigError(
            f"AWS profile '{profile}' not found.",
            hint="Run `thingflash login`, or check `aws configure list-profiles` "
            "and your manifest's aws.profile.",
        ) from exc
    _use_cli_for_login_session(core)
    return session


def make_client(
    service: str,
    *,
    session: boto3.session.Session | None = None,
    profile: str | None = None,
    region: str | None = None,
) -> Any:
    session = session or build_session(profile=profile, region=region)
    return session.client(service, config=_CLIENT_CONFIG)  # type: ignore[call-overload]


def login_provider_available() -> bool:
    """True if botocore can load and refresh `login_session` profiles by itself."""
    creds = botocore.credentials
    return (
        getattr(creds, "LoginProvider", None) is not None and getattr(creds, "EC", None) is not None
    )


def profile_config(core: botocore.session.Session) -> dict[str, Any]:
    name = core.get_config_variable("profile") or "default"
    profiles: dict[str, dict[str, Any]] = core.full_config.get("profiles", {})
    return dict(profiles.get(name, {}))


def aws_cli_path() -> str | None:
    cli = awscli.find()
    return cli.path if cli is not None and cli.supports_login else None


def _use_cli_for_login_session(core: botocore.session.Session) -> None:
    if login_provider_available() or LOGIN_SESSION_KEY not in profile_config(core):
        return
    cli = aws_cli_path()
    if cli is None:
        return  # botocore raises its own "pip install botocore[crt]" error
    name = core.get_config_variable("profile") or "default"
    command = shlex.join(
        [cli, "configure", "export-credentials", "--profile", name, "--format", "process"]
    )
    provider = _CliLoginProvider(
        profile_name=name,
        load_config=lambda: {"profiles": {name: {"credential_process": command}}},
    )
    resolver = core.get_component("credential_provider")
    resolver.insert_before("login", provider)
