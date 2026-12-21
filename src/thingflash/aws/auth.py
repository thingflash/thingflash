"""How the current AWS credentials were obtained (for `login`, `init` and `doctor`)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import boto3
import botocore.session

from thingflash.aws.session import CLI_LOGIN_METHOD, LOGIN_SESSION_KEY

LONG_LIVED_KEY_RE = re.compile(r"^AKIA[A-Z0-9]{16}$")
ACCESS_KEY_ID_RE = re.compile(r"^(AKIA|ASIA)[A-Z0-9]{16}$")

LOGIN = "login session"
SSO = "SSO"
KEYS = "access keys"
INSTANCE_ROLE = "instance role"
CONTAINER_ROLE = "container role"
ENV = "environment variables"

_LABELS = {
    "login": LOGIN,
    CLI_LOGIN_METHOD: LOGIN,
    "sso": SSO,
    "shared-credentials-file": KEYS,
    "config-file": KEYS,
    "iam-role": INSTANCE_ROLE,
    "container-role": CONTAINER_ROLE,
    "env": ENV,
    "assume-role": "assumed role (profile)",
    "assume-role-with-web-identity": "web identity role",
    "custom-process": "credential_process",
}


@dataclass(frozen=True)
class AuthInfo:
    method: str  # botocore's credential method id, e.g. "login", "sso", "env"
    label: str
    long_lived: bool  # an IAM user access key (AKIA...) that never expires

    @property
    def is_login_session(self) -> bool:
        return self.label == LOGIN


def describe(session: boto3.session.Session) -> AuthInfo | None:
    creds = session.get_credentials()
    if creds is None:
        return None
    method = str(getattr(creds, "method", "") or "unknown")
    long_lived = bool(LONG_LIVED_KEY_RE.match(_access_key(creds)))
    return AuthInfo(method=method, label=_LABELS.get(method, method), long_lived=long_lived)


def profile_kind(profile: str | None) -> str | None:
    """'login' / 'sso' / 'keys' for what `~/.aws` configures for this profile, else None."""
    core = botocore.session.get_session()
    name = profile or core.get_config_variable("profile") or "default"
    config: dict[str, Any] = core.full_config.get("profiles", {}).get(name, {})
    if LOGIN_SESSION_KEY in config:
        return "login"
    if "sso_session" in config or "sso_start_url" in config:
        return "sso"
    if "aws_access_key_id" in config or name in _credential_file_profiles(core):
        return "keys"
    return None


def has_stored_keys(profile: str | None) -> bool:
    core = botocore.session.get_session()
    return (profile or "default") in _credential_file_profiles(core)


def _credential_file_profiles(core: botocore.session.Session) -> set[str]:
    path = core.get_config_variable("credentials_file")
    try:
        from botocore.configloader import raw_config_parse

        parsed: dict[str, dict[str, str]] = raw_config_parse(path)
    except Exception:  # noqa: BLE001 - unreadable file simply means "no keys"
        return set()
    return {name for name, values in parsed.items() if "aws_access_key_id" in values}


def _access_key(creds: Any) -> str:
    try:
        frozen = creds.get_frozen_credentials()
    except Exception:  # noqa: BLE001 - expiry is reported elsewhere; here it means "unknown"
        return ""
    return str(frozen.access_key or "")
