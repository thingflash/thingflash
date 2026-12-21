"""`aws login` sessions must yield credentials that refresh on their own.

These tests use a real ``login_session`` profile and token cache, exactly as
``aws login`` writes them; only the network (signin) and the AWS CLI are faked.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import botocore.credentials
import pytest
from awscrt.crypto import EC, ECExportFormat, ECType
from botocore.awsrequest import AWSResponse

from thingflash.aws import session as aws_session

_SESSION_ARN = "arn:aws:iam::123456789012:user/dev_user"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def login_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
        monkeypatch.delenv(var, raising=False)
    config = tmp_path / "config"
    config.write_text(
        f"[profile dev]\nlogin_session = {_SESSION_ARN}\nregion = us-east-1\n", encoding="utf-8"
    )
    cache = tmp_path / "login-cache"
    cache.mkdir()
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv("AWS_LOGIN_CACHE_DIRECTORY", str(cache))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    return cache


def _write_token(cache: Path, *, expires_in: timedelta) -> Path:
    key = EC.new_generate(ECType.P_256).export_key(ECExportFormat.SEC1)
    pem = (
        "-----BEGIN EC PRIVATE KEY-----\n"
        + base64.b64encode(key).decode()
        + "\n-----END EC PRIVATE KEY-----\n"
    )
    token = {
        "accessToken": {
            "accessKeyId": "ASIAOLDOLDOLDOLDOLD1",
            "secretAccessKey": "old-secret",
            "sessionToken": "old-token",
            "accountId": "123456789012",
            "expiresAt": _iso(datetime.now(UTC) + expires_in),
        },
        "tokenType": "aws_sigv4",
        "refreshToken": "refresh-1",
        "idToken": "id",
        "clientId": "arn:aws:signin:::devtools/same-device",
        "dpopKey": pem,
        "loginSession": _SESSION_ARN,
    }
    path = cache / (hashlib.sha256(_SESSION_ARN.encode()).hexdigest() + ".json")
    path.write_text(json.dumps(token), encoding="utf-8")
    return path


class _Raw:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def stream(self, **_kwargs: Any) -> Any:
        yield self._body


def test_login_session_profile_yields_refreshable_credentials(login_profile: Path) -> None:
    assert aws_session.login_provider_available(), "botocore[crt] must be installed"
    token_file = _write_token(login_profile, expires_in=timedelta(minutes=1))
    session = aws_session.build_session(profile="dev", region="us-east-1")

    sent: list[dict[str, Any]] = []

    def fake_signin(request: Any, **_kwargs: Any) -> AWSResponse:
        sent.append({"dpop": request.headers.get("DPoP"), "body": json.loads(request.body)})
        # The wire body is the token itself (the model's `tokenOutput` is the payload).
        body = {
            "accessToken": {
                "accessKeyId": "ASIANEWNEWNEWNEWNEW2",
                "secretAccessKey": "new-secret",
                "sessionToken": "new-token",
            },
            "tokenType": "aws_sigv4",
            "expiresIn": 900,
            "refreshToken": "refresh-2",
        }
        return AWSResponse(request.url, 200, {}, _Raw(json.dumps(body).encode()))

    session.events.register("before-send.signin.CreateOAuth2Token", fake_signin)

    creds = session.get_credentials()
    assert isinstance(creds, botocore.credentials.RefreshableCredentials)
    assert creds.method == "login"

    # The cached credentials expire in 1 minute: reading them must refresh first.
    frozen = creds.get_frozen_credentials()
    assert frozen.access_key == "ASIANEWNEWNEWNEWNEW2"
    assert frozen.token == "new-token"
    assert len(sent) == 1
    assert sent[0]["dpop"], "refresh requests are signed with the session's DPoP key"
    assert sent[0]["body"]["refreshToken"] == "refresh-1"

    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["refreshToken"] == "refresh-2"
    assert saved["accessToken"]["accessKeyId"] == "ASIANEWNEWNEWNEWNEW2"


@pytest.mark.skipif(sys.platform == "win32", reason="fake AWS CLI is a POSIX shell script")
def test_without_crt_falls_back_to_aws_cli_credential_process(
    login_profile: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(botocore.credentials, "EC", None)
    assert not aws_session.login_provider_available()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.log"
    soon = _iso(datetime.now(UTC) + timedelta(minutes=1))
    later = _iso(datetime.now(UTC) + timedelta(hours=1))
    fake_aws = bin_dir / "aws"
    fake_aws.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "aws-cli/2.33.0 Python/3.13"; exit 0; fi\n'
        f'echo "$@" >> "{calls}"\n'
        f'n=$(wc -l < "{calls}" | tr -d " ")\n'
        'if [ "$n" = "1" ]; then exp="' + soon + '"; else exp="' + later + '"; fi\n'
        'printf \'{"Version": 1, "AccessKeyId": "ASIACLI%s", '
        '"SecretAccessKey": "s", "SessionToken": "t", "Expiration": "%s"}\' "$n" "$exp"\n',
        encoding="utf-8",
    )
    fake_aws.chmod(fake_aws.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    session = aws_session.build_session(profile="dev", region="us-east-1")
    creds = session.get_credentials()
    assert isinstance(creds, botocore.credentials.RefreshableCredentials)
    assert creds.method == aws_session.CLI_LOGIN_METHOD

    # First answer expires in a minute, so reading the credentials asks the CLI again.
    assert creds.get_frozen_credentials().access_key == "ASIACLI2"
    first_call = calls.read_text(encoding="utf-8").splitlines()[0]
    assert first_call == "configure export-credentials --profile dev --format process"


def test_profiles_without_login_session_are_untouched(
    login_profile: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(botocore.credentials, "EC", None)
    config = tmp_path / "config"
    config.write_text("[profile keys]\nregion = us-east-1\n", encoding="utf-8")
    (tmp_path / "credentials").write_text(
        "[keys]\naws_access_key_id = AKIAEXAMPLEEXAMPLE12\naws_secret_access_key = x\n",
        encoding="utf-8",
    )
    creds = aws_session.build_session(profile="keys").get_credentials()
    assert creds is not None and creds.method == "shared-credentials-file"
