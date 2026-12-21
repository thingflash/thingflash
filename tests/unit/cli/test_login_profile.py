"""`aws login` refuses a profile that already holds access keys (e.g. `default` on a
server set up the old way). ThingFlash then signs in to a separate profile, leaves
the keys alone, and points the project at the new profile."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from thingflash.aws import login, sts
from thingflash.cli import setup
from thingflash.cli.commands import project
from thingflash.cli.main import app
from thingflash.core import awscli, scaffold
from thingflash.core.manifest import load_manifest

runner = CliRunner()
_CLI = awscli.AwsCli("/home/u/.local/bin/aws", (2, 44, 5), on_path=True)
_DEFAULT_KEYS = "[default]\naws_access_key_id = AKIAABCDEFGHIJKLMNOP\naws_secret_access_key = s\n"


@pytest.fixture
def aws_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    config, creds = tmp_path / "config", tmp_path / "credentials"
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(creds))
    return config, creds


def _manifest(path: Path, profile: str = "default") -> Path:
    config = scaffold.ProjectConfig(name="demo", profile=profile)
    path.write_text(scaffold.render_manifest(config), encoding="utf-8")
    return path


# --- choosing the profile ---------------------------------------------------------


def test_profile_without_keys_is_used_as_is(aws_files: tuple[Path, Path]) -> None:
    assert setup.login_profile("default") == "default"
    assert setup.login_profile("dev") == "dev"


def test_profile_with_keys_gets_a_separate_login_profile(aws_files: tuple[Path, Path]) -> None:
    _, creds = aws_files
    creds.write_text(
        _DEFAULT_KEYS + "[work]\naws_access_key_id = AKIAABCDEFGHIJKLMNOQ\n"
        "aws_secret_access_key = s\n"
        "[thingflash]\naws_access_key_id = AKIAABCDEFGHIJKLMNOR\naws_secret_access_key = s\n",
        encoding="utf-8",
    )
    assert setup.login_profile("work") == "work-login"
    assert setup.login_profile("default") == "thingflash-2"  # `thingflash` has keys too


def test_earlier_login_profile_is_reused(aws_files: tuple[Path, Path]) -> None:
    config, creds = aws_files
    creds.write_text(_DEFAULT_KEYS, encoding="utf-8")
    config.write_text(
        "[profile thingflash]\nlogin_session = arn:aws:iam::123456789012:user/dev\n",
        encoding="utf-8",
    )
    assert setup.login_profile("default") == "thingflash"


# --- thingflash login -------------------------------------------------------------


def test_login_with_keys_in_default_signs_in_to_thingflash_profile(
    moto_aws: None,
    aws_files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    config, creds = aws_files
    creds.write_text(_DEFAULT_KEYS, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    manifest = _manifest(tmp_path / "thingflash.yaml")
    commands: list[list[str]] = []

    def fake_login(cmd: list[str]) -> login.LoginResult:
        # What `aws login` leaves behind: temporary credentials for the new profile.
        commands.append(cmd)
        config.write_text("[profile thingflash]\nregion = us-east-1\n", encoding="utf-8")
        creds.write_text(
            _DEFAULT_KEYS + "[thingflash]\naws_access_key_id = ASIAABCDEFGHIJKLMNOP\n"
            "aws_secret_access_key = s\naws_session_token = t\n",
            encoding="utf-8",
        )
        return login.LoginResult(0)

    monkeypatch.setattr(setup.awscli, "find", lambda: _CLI)
    monkeypatch.setattr(setup.login, "run", fake_login)
    result = runner.invoke(app, ["login", "--remote", "--yes"])

    assert result.exit_code == 0, result.output
    assert commands == [
        [_CLI.path, "login", "--profile", "thingflash", "--region", "us-east-1", "--remote"]
    ]
    assert "already has access keys" in result.stdout
    assert "thingflash.yaml now uses profile thingflash" in result.stdout
    assert load_manifest(manifest).aws.profile == "thingflash"
    assert creds.read_text(encoding="utf-8").startswith(_DEFAULT_KEYS)  # keys untouched


def test_init_reuses_an_existing_login_profile(
    aws_files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, creds = aws_files
    creds.write_text(_DEFAULT_KEYS, encoding="utf-8")
    identity = sts.Identity("123456789012", "arn:aws:iam::123456789012:user/dev", "X")

    def existing(profile: str, _region: str) -> setup.SignedIn | None:
        # The keys in `default` no longer work; `thingflash` has a live login session.
        return setup.SignedIn(object(), identity, profile) if profile != "default" else None  # type: ignore[arg-type]

    monkeypatch.setattr(setup, "existing_credentials", existing)
    monkeypatch.setattr(setup, "report_identity", lambda *_a: None)
    monkeypatch.setattr(setup, "ensure_aws_cli", lambda **_k: pytest.fail("no CLI needed"))
    signed = setup.ensure_signed_in("default", "us-east-1")
    assert signed is not None
    assert signed.profile == "thingflash"


def test_project_is_left_alone_when_it_uses_another_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = _manifest(tmp_path / "thingflash.yaml", profile="prod")
    before = manifest.read_text(encoding="utf-8")
    project._use_profile(manifest, "default", "thingflash", ask=False)
    assert manifest.read_text(encoding="utf-8") == before
    assert "--profile thingflash" in capsys.readouterr().out


# --- editing the manifest ---------------------------------------------------------


def test_set_manifest_profile_changes_only_that_line(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path / "thingflash.yaml")
    before = manifest.read_text(encoding="utf-8")
    assert scaffold.set_manifest_profile(manifest, "default", "thingflash")
    after = manifest.read_text(encoding="utf-8")
    assert after == before.replace("  profile: default\n", "  profile: thingflash\n")


def test_set_manifest_profile_keeps_quotes_and_comments(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path / "thingflash.yaml")
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(
        text.replace("  profile: default\n", '  profile: "default"  # my keys\n'),
        encoding="utf-8",
    )
    assert scaffold.set_manifest_profile(manifest, "default", "thingflash")
    assert '  profile: "thingflash"  # my keys\n' in manifest.read_text(encoding="utf-8")


def test_set_manifest_profile_refuses_when_profile_differs(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path / "thingflash.yaml", profile="prod")
    before = manifest.read_text(encoding="utf-8")
    assert not scaffold.set_manifest_profile(manifest, "default", "thingflash")
    assert manifest.read_text(encoding="utf-8") == before


# --- messages ----------------------------------------------------------------------


def test_cli_refusal_for_profile_with_keys_is_detected() -> None:
    code = (
        'import sys; sys.stderr.write("aws: [ERROR]: An error occurred (Configuration): '
        "Profile 'default' is already configured with Access Key credentials.\\n\"); "
        "sys.exit(253)"
    )
    result = login.run([sys.executable, "-c", code])
    assert result.profile_has_keys
    assert not result.missing_permission


def test_profile_with_keys_failure_does_not_blame_the_policy(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup.explain_login_failure(login.LoginResult(253, profile_has_keys=True), "default")
    out = capsys.readouterr().out
    assert "already has access keys" in out
    assert "thingflash login --profile default-login" in out
    assert login.SIGNIN_POLICY not in out


def test_unknown_failure_does_not_blame_the_policy(capsys: pytest.CaptureFixture[str]) -> None:
    setup.explain_login_failure(login.LoginResult(1), "default")
    out = capsys.readouterr().out
    assert "exit code 1" in out
    assert login.SIGNIN_POLICY not in out
