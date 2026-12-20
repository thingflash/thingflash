import subprocess
from typing import Any

import pytest

from thingflash.core import tools
from thingflash.core.constants import OK, WARN


def test_python_check_passes_on_supported_version() -> None:
    assert tools.check_python().status == OK


def test_missing_tool_warns_with_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools.shutil, "which", lambda _name: None)
    monkeypatch.setattr(tools.sys, "platform", "linux")
    check = tools.check_tool(tools.AWS_CLI)
    assert check.status == WARN
    assert check.fixable
    assert check.hint is not None and "awscli-exe-linux" in check.hint


def _fake_run(stdout: str) -> Any:
    def run(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")

    return run


def test_aws_cli_v2_is_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(tools.subprocess, "run", _fake_run("aws-cli/2.15.0 Python/3.11.6 Darwin"))
    check = tools.check_tool(tools.AWS_CLI)
    assert check.status == OK
    assert check.detail == "aws-cli/2.15.0"


def test_aws_cli_v1_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(tools.subprocess, "run", _fake_run("aws-cli/1.29.0 Python/3.8"))
    check = tools.check_tool(tools.AWS_CLI)
    assert check.status == WARN
    assert "v1" in check.detail


def test_brew_install_command_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools.sys, "platform", "darwin")
    monkeypatch.setattr(tools.shutil, "which", lambda name: "/opt/homebrew/bin/brew")
    assert tools.brew_install_command(tools.AWS_CLI) == ["brew", "install", "awscli"]

    monkeypatch.setattr(tools.sys, "platform", "linux")
    assert tools.brew_install_command(tools.AWS_CLI) is None
