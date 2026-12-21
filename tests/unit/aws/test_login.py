from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from thingflash.aws import auth, login
from thingflash.cli import setup
from thingflash.cli.main import app
from thingflash.core import awscli

runner = CliRunner()


@pytest.mark.parametrize(
    ("env", "platform", "expected"),
    [
        ({"SSH_CONNECTION": "1.2.3.4 5 6.7.8.9 22"}, "darwin", True),
        ({"SSH_TTY": "/dev/pts/0", "DISPLAY": ":0"}, "linux", True),
        ({}, "linux", True),  # headless Linux server
        ({"DISPLAY": ":0"}, "linux", False),
        ({"WAYLAND_DISPLAY": "wayland-0"}, "linux", False),
        ({}, "darwin", False),
        ({}, "win32", False),
    ],
)
def test_needs_remote(env: dict[str, str], platform: str, expected: bool) -> None:
    assert login.needs_remote(env, platform) is expected


def test_login_command() -> None:
    assert login.login_command("aws", "dev", "us-east-1", remote=False) == [
        "aws",
        "login",
        "--profile",
        "dev",
        "--region",
        "us-east-1",
    ]
    assert login.login_command("aws", "dev", "eu-west-1", remote=True)[-1] == "--remote"
    assert login.login_command("aws", "dev", "x", remote=False, sso=True) == [
        "aws",
        "sso",
        "login",
        "--profile",
        "dev",
    ]


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_run_success() -> None:
    result = login.run(_python("import sys; sys.exit(0)"))
    assert result.ok
    assert not result.missing_permission


def test_run_detects_missing_signin_policy(capfd: pytest.CaptureFixture[str]) -> None:
    code = (
        "import sys; sys.stderr.write('An error occurred (AccessDeniedException): "
        "INSUFFICIENT_PERMISSIONS\\n'); sys.exit(255)"
    )
    result = login.run(_python(code))
    assert not result.ok
    assert result.exit_code == 255
    assert result.missing_permission
    assert "INSUFFICIENT_PERMISSIONS" in capfd.readouterr().err  # passed through live


def test_run_other_failure_is_not_blamed_on_policy() -> None:
    result = login.run(_python("import sys; sys.stderr.write('network down'); sys.exit(1)"))
    assert not result.ok
    assert not result.missing_permission


_CLI = awscli.AwsCli("/usr/local/bin/aws", (2, 32, 4), on_path=True)


def test_login_command_signs_in_and_verifies(
    moto_aws: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    config, creds = tmp_path / "config", tmp_path / "credentials"
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(creds))
    commands: list[list[str]] = []

    def fake_login(cmd: list[str]) -> login.LoginResult:
        # Stand-in for what `aws login` leaves behind: a profile with temporary credentials.
        commands.append(cmd)
        config.write_text("[profile dev]\nregion = eu-west-1\n", encoding="utf-8")
        creds.write_text(
            "[dev]\naws_access_key_id = ASIAABCDEFGHIJKLMNOP\n"
            "aws_secret_access_key = s\naws_session_token = t\n",
            encoding="utf-8",
        )
        return login.LoginResult(0)

    monkeypatch.setattr(setup.awscli, "find", lambda: _CLI)
    monkeypatch.setattr(setup.login, "run", fake_login)
    result = runner.invoke(app, ["login", "--profile", "dev", "--region", "eu-west-1", "--remote"])
    assert result.exit_code == 0, result.output
    assert commands == [
        ["/usr/local/bin/aws", "login", "--profile", "dev", "--region", "eu-west-1", "--remote"]
    ]
    assert "Signed in as" in result.stdout
    assert "eu-west-1" in result.stdout
    assert "no browser" in result.stdout


def test_login_command_explains_missing_policy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(setup.awscli, "find", lambda: _CLI)
    monkeypatch.setattr(
        setup.login, "run", lambda _cmd: login.LoginResult(255, missing_permission=True)
    )
    result = runner.invoke(app, ["login", "--no-remote"])
    assert result.exit_code == 1
    assert login.SIGNIN_POLICY in result.stdout
    assert "root user needs nothing extra" in result.stdout


def test_login_command_needs_new_enough_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    old = awscli.AwsCli("/usr/bin/aws", (2, 15, 0), on_path=True)
    monkeypatch.setattr(setup.awscli, "find", lambda: old)
    monkeypatch.setattr(setup.awscli, "platform_key", lambda: "win32")
    ran: list[object] = []
    monkeypatch.setattr(setup.login, "run", lambda cmd: ran.append(cmd))
    result = runner.invoke(app, ["login"])
    assert result.exit_code == 1
    assert "too old" in result.stdout
    assert ran == []


# --- auth detection --------------------------------------------------------------


def test_describe_flags_long_lived_env_keys(
    moto_aws: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from thingflash.aws.session import build_session

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAABCDEFGHIJKLMNOP")
    monkeypatch.delenv("AWS_SESSION_TOKEN")
    info = auth.describe(build_session())
    assert info is not None
    assert info.label == auth.ENV
    assert info.long_lived

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "ASIAABCDEFGHIJKLMNOP")
    info = auth.describe(build_session())
    assert info is not None and not info.long_lived


def test_profile_kind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "config"
    config.write_text(
        "[profile web]\nlogin_session = arn:aws:iam::1:user/a\n"
        "[profile corp]\nsso_session = corp\n"
        "[profile ci]\nregion = us-east-1\n",
        encoding="utf-8",
    )
    creds = tmp_path / "credentials"
    creds.write_text("[ci]\naws_access_key_id = AKIA\naws_secret_access_key = x\n", "utf-8")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(creds))
    assert auth.profile_kind("web") == "login"
    assert auth.profile_kind("corp") == "sso"
    assert auth.profile_kind("ci") == "keys"
    assert auth.profile_kind("nope") is None
    assert auth.has_stored_keys("ci")
    assert not auth.has_stored_keys("web")
