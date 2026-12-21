from __future__ import annotations

import configparser
import os
import re
from dataclasses import dataclass
from pathlib import Path

from thingflash.aws.session import AWSConfigError, build_session
from thingflash.core.errors import ValidationError

IAM_SECURITY_CREDENTIALS_URL = "https://console.aws.amazon.com/iam/home#/security_credentials"
IAM_USERS_URL = "https://console.aws.amazon.com/iam/home#/users"

_ACCESS_KEY_RE = re.compile(r"^[A-Z0-9]{16,128}$")
_PROFILE_RE = re.compile(r"^[A-Za-z0-9_.+@-]{1,64}$")


@dataclass
class SavedProfile:
    profile: str
    credentials_file: str
    config_file: str


def credentials_file() -> Path:
    env = os.environ.get("AWS_SHARED_CREDENTIALS_FILE")
    return Path(env).expanduser() if env else Path.home() / ".aws" / "credentials"


def config_file() -> Path:
    env = os.environ.get("AWS_CONFIG_FILE")
    return Path(env).expanduser() if env else Path.home() / ".aws" / "config"


def has_credentials(profile: str | None) -> bool:
    try:
        session = build_session(profile=profile)
    except AWSConfigError:
        return False
    return session.get_credentials() is not None


def save_profile(
    profile: str,
    access_key_id: str,
    secret_access_key: str,
    region: str,
    session_token: str | None = None,
) -> SavedProfile:
    access_key_id = access_key_id.strip()
    secret_access_key = secret_access_key.strip()
    _validate(profile, access_key_id, secret_access_key)

    creds_path = credentials_file()
    values = {"aws_access_key_id": access_key_id, "aws_secret_access_key": secret_access_key}
    token = (session_token or "").strip()
    if token:
        values["aws_session_token"] = token
    # A token left over from older temporary keys would break these new keys.
    _update_ini(creds_path, profile, values, remove=() if token else ("aws_session_token",))
    cfg_path = config_file()
    # In ~/.aws/config every profile except "default" lives under "[profile <name>]".
    section = profile if profile == "default" else f"profile {profile}"
    _update_ini(cfg_path, section, {"region": region, "output": "json"})
    return SavedProfile(profile, str(creds_path), str(cfg_path))


def _validate(profile: str, access_key_id: str, secret_access_key: str) -> None:
    if not _PROFILE_RE.match(profile):
        raise ValidationError(f"Invalid AWS profile name: {profile!r}", code="INVALID_PROFILE")
    if not _ACCESS_KEY_RE.match(access_key_id):
        raise ValidationError(
            "That does not look like an AWS access key ID.",
            code="INVALID_ACCESS_KEY",
            hint="Access key IDs are 20 upper-case letters/digits and start with AKIA.",
        )
    if len(secret_access_key) < 16 or any(c.isspace() for c in secret_access_key):
        raise ValidationError(
            "That does not look like an AWS secret access key.",
            code="INVALID_SECRET_KEY",
            hint="Paste the 40-character secret shown once when the key was created.",
        )


def _update_ini(
    path: Path, section: str, values: dict[str, str], *, remove: tuple[str, ...] = ()
) -> None:
    parser = configparser.RawConfigParser()
    if path.exists():
        parser.read(path)
    if not parser.has_section(section):
        parser.add_section(section)
    for key, value in values.items():
        parser.set(section, key, value)
    for key in remove:
        parser.remove_option(section, key)

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        parser.write(handle)
    os.chmod(path, 0o600)
