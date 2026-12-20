import configparser
import stat
from pathlib import Path

import pytest

from thingflash.aws import credentials
from thingflash.core.errors import ValidationError

_KEY = "AKIAIOSFODNN7EXAMPLE"
_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


@pytest.fixture
def aws_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    creds = tmp_path / "aws" / "credentials"
    config = tmp_path / "aws" / "config"
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(creds))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
        monkeypatch.delenv(var, raising=False)
    return creds, config


def _read(path: Path) -> configparser.RawConfigParser:
    parser = configparser.RawConfigParser()
    parser.read(path)
    return parser


def test_save_default_profile(aws_files: tuple[Path, Path]) -> None:
    creds, config = aws_files
    credentials.save_profile("default", _KEY, _SECRET, "ap-northeast-2")

    assert _read(creds).get("default", "aws_access_key_id") == _KEY
    assert _read(creds).get("default", "aws_secret_access_key") == _SECRET
    assert _read(config).get("default", "region") == "ap-northeast-2"
    assert stat.S_IMODE(creds.stat().st_mode) == 0o600


def test_save_named_profile_keeps_others(aws_files: tuple[Path, Path]) -> None:
    creds, config = aws_files
    credentials.save_profile("default", _KEY, _SECRET, "us-east-1")
    credentials.save_profile("iot", "AKIAOTHERKEY00000000", _SECRET, "eu-west-1")

    assert _read(creds).get("default", "aws_access_key_id") == _KEY
    assert _read(creds).get("iot", "aws_access_key_id") == "AKIAOTHERKEY00000000"
    # Named profiles use "[profile <name>]" in ~/.aws/config.
    assert _read(config).get("profile iot", "region") == "eu-west-1"


def test_saved_profile_is_visible_to_boto3(aws_files: tuple[Path, Path]) -> None:
    assert not credentials.has_credentials("iot")
    credentials.save_profile("iot", _KEY, _SECRET, "us-east-1")
    assert credentials.has_credentials("iot")


@pytest.mark.parametrize(
    ("key", "secret"),
    [("not-a-key", _SECRET), (_KEY, "short"), (_KEY, "has spaces in the secret value")],
)
def test_save_rejects_malformed_keys(aws_files: tuple[Path, Path], key: str, secret: str) -> None:
    with pytest.raises(ValidationError):
        credentials.save_profile("default", key, secret, "us-east-1")
    assert not aws_files[0].exists()
