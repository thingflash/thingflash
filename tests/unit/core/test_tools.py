import subprocess
from typing import Any

import pytest

from thingflash.core import awscli, tools
from thingflash.core.constants import OK, WARN


def test_python_check_passes_on_supported_version() -> None:
    assert tools.check_python().status == OK


def test_missing_tool_warns_with_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools.awscli, "find", lambda: None)
    monkeypatch.setattr(tools.shutil, "which", lambda _name: None)
    monkeypatch.setattr(tools.sys, "platform", "linux")
    check = tools.check_tool(tools.AWS_CLI)
    assert check.status == WARN
    assert check.fixable
    assert check.hint is not None and "awscli-exe-linux" in check.hint
    assert "sudo" not in check.hint
    assert "-b ~/.local/bin" in check.hint


def _fake_run(stdout: str) -> Any:
    def run(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")

    return run


def _with_cli(
    monkeypatch: pytest.MonkeyPatch, version: tuple[int, int, int] | None, *, on_path: bool = True
) -> None:
    cli = awscli.AwsCli("/usr/local/bin/aws", version, on_path=on_path)
    monkeypatch.setattr(tools.awscli, "find", lambda: cli)


def test_aws_cli_with_login_support_is_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_cli(monkeypatch, (2, 32, 4))
    check = tools.check_tool(tools.AWS_CLI)
    assert check.status == OK
    assert check.detail == "aws-cli/2.32.4"


def test_aws_cli_too_old_for_login_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_cli(monkeypatch, (2, 15, 0))
    check = tools.check_tool(tools.AWS_CLI)
    assert check.status == WARN
    assert check.fixable
    assert "2.32.0" in check.detail


def test_aws_cli_v1_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_cli(monkeypatch, (1, 29, 0))
    check = tools.check_tool(tools.AWS_CLI)
    assert check.status == WARN
    assert "v1" in check.detail


def test_aws_cli_off_path_is_ok_with_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_cli(monkeypatch, (2, 33, 0), on_path=False)
    check = tools.check_tool(tools.AWS_CLI)
    assert check.status == OK
    assert check.hint is not None and "PATH" in check.hint


def test_git_version_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(tools.subprocess, "run", _fake_run("git version 2.43.0"))
    check = tools.check_tool(tools.GIT)
    assert check.status == OK
    assert check.detail == "git version 2.43.0"


def test_brew_install_command_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools.sys, "platform", "darwin")
    monkeypatch.setattr(tools.shutil, "which", lambda name: "/opt/homebrew/bin/brew")
    assert tools.brew_install_command(tools.AWS_CLI) == ["brew", "install", "awscli"]

    monkeypatch.setattr(tools.sys, "platform", "linux")
    assert tools.brew_install_command(tools.AWS_CLI) is None
