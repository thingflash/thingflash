from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from thingflash.aws import login, sts
from thingflash.aws.session import build_session
from thingflash.cli import setup
from thingflash.cli.main import app
from thingflash.cli.output import console
from thingflash.core import awscli, doctor
from thingflash.core.checks import Check
from thingflash.core.constants import FAIL, OK

runner = CliRunner()
_CLI = awscli.AwsCli("/home/u/.local/bin/aws", (2, 32, 4), on_path=True)
_KEY_ID = "AKIAABCDEFGHIJKLMNOP"
_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


def _forbid(name: str) -> Any:
    def fail(*_a: object, **_k: object) -> Any:
        raise AssertionError(f"{name} must not be called")

    return fail


@pytest.fixture
def aws_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    config, creds = tmp_path / "config", tmp_path / "credentials"
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(creds))
    return config, creds


@pytest.fixture
def no_env_credentials(moto_aws: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """moto still answers AWS calls, but nothing provides credentials up front."""
    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")


class _Prompts:
    """Scripted answers for typer.prompt/confirm; records every question asked."""

    def __init__(self, answers: list[str]) -> None:
        self.answers: Iterator[str] = iter(answers)
        self.asked: list[str] = []

    def prompt(self, text: str, **_kwargs: Any) -> str:
        self.asked.append(text)
        return next(self.answers)


def _script(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> _Prompts:
    prompts = _Prompts(answers)
    monkeypatch.setattr(setup.typer, "prompt", prompts.prompt)
    return prompts


# --- resolution order -------------------------------------------------------------


def test_working_credentials_skip_login_entirely(
    moto_aws: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup, "ensure_aws_cli", _forbid("ensure_aws_cli"))
    monkeypatch.setattr(setup.login, "run", _forbid("aws login"))
    signed = setup.ensure_signed_in("default", "us-east-1")
    assert signed is not None
    assert signed.identity.account


def test_instance_role_is_used_without_login(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class _Creds:
        method = "iam-role"

        def get_frozen_credentials(self) -> Any:
            return type("F", (), {"access_key": "ASIAINSTANCEROLE0001"})()

    class _Session:
        def get_credentials(self) -> _Creds:
            return _Creds()

    arn = "arn:aws:sts::123456789012:assumed-role/ec2-thingflash/i-0abc"
    monkeypatch.setattr(setup, "build_session", lambda **_k: _Session())
    monkeypatch.setattr(
        setup.sts, "get_caller_identity", lambda _s: sts.Identity("123456789012", arn, "X")
    )
    monkeypatch.setattr(setup, "ensure_aws_cli", _forbid("ensure_aws_cli"))
    signed = setup.ensure_signed_in("default", "us-east-1")
    assert signed is not None
    out = capsys.readouterr().out
    assert "assumed-role/ec2-thingflash/i-0abc" in out
    assert "instance role" in out


def test_without_credentials_runs_aws_login_then_verifies(
    no_env_credentials: None,
    aws_files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, creds = aws_files
    commands: list[list[str]] = []

    def fake_login(cmd: list[str]) -> login.LoginResult:
        commands.append(cmd)
        config.write_text("[profile dev]\nregion = us-east-1\n", encoding="utf-8")
        creds.write_text(
            "[dev]\naws_access_key_id = ASIAABCDEFGHIJKLMNOP\n"
            "aws_secret_access_key = s\naws_session_token = t\n",
            encoding="utf-8",
        )
        return login.LoginResult(0)

    monkeypatch.setattr(setup.awscli, "find", lambda: _CLI)
    monkeypatch.setattr(setup.login, "run", fake_login)
    monkeypatch.setattr(setup.login, "needs_remote", lambda: True)
    monkeypatch.setattr(setup, "prompt_choice", _forbid("keys prompt"))

    signed = setup.ensure_signed_in("dev", "us-east-1")
    assert signed is not None
    assert commands == [
        [_CLI.path, "login", "--profile", "dev", "--region", "us-east-1", "--remote"]
    ]


def test_failed_login_falls_back_to_keys(
    no_env_credentials: None,
    aws_files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(setup.awscli, "find", lambda: _CLI)
    monkeypatch.setattr(setup.login, "run", lambda _cmd: login.LoginResult(0, interrupted=True))
    prompts = _script(monkeypatch, ["keys", _KEY_ID, _SECRET])
    signed = setup.ensure_signed_in("dev", "us-east-1")
    assert signed is not None
    assert prompts.asked[0].startswith("  How do you want to continue? [keys/sso/skip]")


def test_declined_cli_install_goes_straight_to_keys(
    no_env_credentials: None,
    aws_files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(setup, "ensure_aws_cli", lambda **_k: None)
    monkeypatch.setattr(setup.login, "run", _forbid("aws login"))
    prompts = _script(monkeypatch, ["skip"])
    assert setup.ensure_signed_in("dev", "us-east-1") is None
    assert prompts.asked == ["  How do you want to continue? [keys/skip]"]


# --- access-key fallback --------------------------------------------------------


def test_pasted_access_key_id_counts_as_choosing_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    _script(monkeypatch, [_KEY_ID])
    assert setup.prompt_choice("Q", ["keys", "skip"], default="keys") == ("keys", _KEY_ID)


@pytest.mark.parametrize("pasted", ["ASIAABCDEFGHIJKLMNOP"])
def test_pasted_temporary_key_id_also_counts(monkeypatch: pytest.MonkeyPatch, pasted: str) -> None:
    _script(monkeypatch, [pasted])
    assert setup.prompt_choice("Q", ["keys", "skip"], default="keys") == ("keys", pasted)


def test_invalid_answer_is_never_echoed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _script(monkeypatch, [_SECRET, "skip"])
    assert setup.prompt_choice("Q", ["keys", "skip"], default="keys") == ("skip", None)
    assert _SECRET not in capsys.readouterr().out


def test_pasted_key_is_used_and_secrets_stay_out_of_output(
    no_env_credentials: None,
    aws_files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, creds = aws_files
    monkeypatch.setattr(setup, "ensure_aws_cli", lambda **_k: None)
    prompts = _script(monkeypatch, [_KEY_ID, _SECRET])
    signed = setup.ensure_signed_in("dev", "us-east-1")
    assert signed is not None
    # The pasted key ID is not asked for again; only the secret follows.
    assert prompts.asked == [
        "  How do you want to continue? [keys/skip]",
        "  AWS Secret Access Key",
    ]
    out = capsys.readouterr().out
    assert _SECRET not in out
    assert _KEY_ID not in out
    assert _KEY_ID in creds.read_text(encoding="utf-8")


def test_temporary_keys_ask_for_session_token(
    no_env_credentials: None,
    aws_files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, creds = aws_files
    prompts = _script(monkeypatch, [_SECRET, "the-session-token"])
    signed = setup.prompt_access_keys("dev", "us-east-1", key_id="ASIAABCDEFGHIJKLMNOP")
    assert signed is not None
    assert prompts.asked[-1].startswith("  AWS Session Token")
    assert "aws_session_token = the-session-token" in creds.read_text(encoding="utf-8")


# --- permissions ------------------------------------------------------------------


def _check(status: str, *, url: str | None = None) -> Check:
    return Check("aws-permissions", status, "no ThingFlash permissions yet", fixable=True, url=url)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def test_polling_stops_when_permissions_arrive() -> None:
    clock = _Clock()
    answers = iter([_check(FAIL), _check(FAIL), _check(OK)])
    latest = setup.wait_for_permissions(
        lambda: next(answers), _check(FAIL), sleep=clock.sleep, clock=clock
    )
    assert latest.status == OK
    assert clock.sleeps == [5.0, 5.0, 5.0]


def test_polling_times_out_after_ten_minutes(capsys: pytest.CaptureFixture[str]) -> None:
    clock = _Clock()
    calls: list[int] = []

    def recheck() -> Check:
        calls.append(1)
        return _check(FAIL)

    latest = setup.wait_for_permissions(recheck, _check(FAIL), sleep=clock.sleep, clock=clock)
    assert latest.status == FAIL
    assert clock.now == setup.POLL_TIMEOUT_S == 600
    assert len(calls) == 600 / 5
    out = capsys.readouterr().out
    assert "10 minutes" in out
    assert "thingflash doctor" in out


def test_ctrl_c_stops_polling_with_a_hint(capsys: pytest.CaptureFixture[str]) -> None:
    def interrupted(_seconds: float) -> None:
        raise KeyboardInterrupt

    latest = setup.wait_for_permissions(lambda: _check(OK), _check(FAIL), sleep=interrupted)
    assert latest.status == FAIL
    assert "Finish later with `thingflash doctor`" in capsys.readouterr().out


def _signed(arn: str = "arn:aws:iam::123456789012:user/dev_user") -> setup.SignedIn:
    return setup.SignedIn(object(), sts.Identity("123456789012", arn, "X"))  # type: ignore[arg-type]


def test_permissions_already_in_place(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup.doctor, "check_permissions", lambda *_a: _check(OK))
    monkeypatch.setattr(setup.doctor, "can_write_iam", _forbid("can_write_iam"))
    assert setup.ensure_permissions(_signed(), "us-east-1")


def test_iam_writer_gets_policy_after_one_named_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    results = iter([_check(FAIL), _check(OK)])
    monkeypatch.setattr(setup.doctor, "check_permissions", lambda *_a: next(results))
    monkeypatch.setattr(setup.doctor, "can_write_iam", lambda *_a: True)
    questions: list[str] = []
    monkeypatch.setattr(setup.typer, "confirm", lambda q, **_k: questions.append(q) or True)
    attached: list[str] = []

    def attach(_session: object, identity: sts.Identity) -> doctor.PermissionFix:
        attached.append(identity.arn)
        return doctor.PermissionFix("user", "dev_user", "ThingFlashDeploy", "arn:policy")

    monkeypatch.setattr(setup.doctor, "attach_thingflash_policy", attach)
    monkeypatch.setattr(setup.time, "sleep", lambda _s: None)
    assert setup.ensure_permissions(_signed(), "us-east-1")
    assert len(questions) == 1
    assert "IAM user 'dev_user'" in questions[0]
    assert "123456789012" in questions[0]
    assert attached


def test_non_admin_gets_link_and_automatic_polling(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = "https://us-east-1.console.aws.amazon.com/cloudformation/home#/stacks/quickcreate?x"
    results = iter([_check(FAIL, url=url), _check(FAIL, url=url), _check(OK)])
    monkeypatch.setattr(setup.doctor, "check_permissions", lambda *_a: next(results))
    monkeypatch.setattr(setup.doctor, "can_write_iam", lambda *_a: False)
    monkeypatch.setattr(setup.login, "needs_remote", lambda: True)  # headless: no browser prompt
    monkeypatch.setattr(setup.typer, "confirm", _forbid("confirm"))
    monkeypatch.setattr(setup.time, "sleep", lambda _s: None)
    assert setup.ensure_permissions(_signed(), "us-east-1")
    out = capsys.readouterr().out
    assert url in out
    assert "Permissions ready" in out
    assert "Re-check" not in out


def test_root_needs_no_bootstrap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup.doctor, "check_permissions", _forbid("check_permissions"))
    assert setup.ensure_permissions(_signed("arn:aws:iam::123456789012:root"), "us-east-1")


# --- init, end to end (moto) -------------------------------------------------------


def test_init_guided_reaches_permissions_ready(
    moto_aws: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(setup, "is_interactive", lambda **_k: True)
    monkeypatch.setattr("thingflash.core.tools.check_tools", lambda: [])
    monkeypatch.setattr(console, "width", 200)
    result = runner.invoke(
        app,
        [
            "init",
            "--name",
            "proj",
            "--region",
            "us-east-1",
            "--thing-type",
            "sensor",
            "--environment",
            "development",
            "--profile",
            "default",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Step 3/4  Sign in to AWS" in result.stdout
    assert "Step 4/4  AWS permissions" in result.stdout
    assert "Signed in as" in result.stdout
    assert "Permissions ready. Next: thingflash plan" in result.stdout
    assert build_session(region="us-east-1") is not None
