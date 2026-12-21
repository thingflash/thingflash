from __future__ import annotations

import os
import stat
import sys
import zipfile
from pathlib import Path

import pytest

from thingflash.core import awscli


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(awscli.Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("aws-cli/2.32.4 Python/3.13.9 Darwin/27.3.0 source/arm64", (2, 32, 4)),
        ("aws-cli/1.29.0 Python/3.8 Linux", (1, 29, 0)),
        ("command not found", None),
        (None, None),
    ],
)
def test_parse_version(text: str | None, expected: tuple[int, int, int] | None) -> None:
    assert awscli.parse_version(text) == expected


def test_supports_login_needs_2_32() -> None:
    assert awscli.AwsCli("aws", (2, 32, 0), True).supports_login
    assert not awscli.AwsCli("aws", (2, 31, 9), True).supports_login
    assert not awscli.AwsCli("aws", None, True).supports_login


def _exe(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths")
def test_find_prefers_user_install_when_path_cli_is_old(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _exe(tmp_path / "usr" / "bin" / "aws")
    new = _exe(home / ".local" / "bin" / "aws")
    monkeypatch.setattr(awscli.shutil, "which", lambda _n: old)
    versions = {old: (2, 15, 0), new: (2, 33, 1)}
    monkeypatch.setattr(awscli, "read_version", lambda p: versions[p])
    monkeypatch.setenv("PATH", "/usr/bin")

    cli = awscli.find()
    assert cli is not None
    assert cli.path == new
    assert cli.supports_login
    assert not cli.on_path


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths")
def test_find_returns_old_cli_when_nothing_better(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _exe(tmp_path / "usr" / "bin" / "aws")
    monkeypatch.setattr(awscli.shutil, "which", lambda _n: old)
    monkeypatch.setattr(awscli, "read_version", lambda _p: (2, 15, 0))
    cli = awscli.find()
    assert cli is not None and cli.path == old and not cli.supports_login


def test_find_none_when_missing(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(awscli.shutil, "which", lambda _n: None)
    assert awscli.find() is None


def test_user_bin_on_path(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", str(home / ".local" / "bin")]))
    assert awscli.user_bin_on_path()
    monkeypatch.setenv("PATH", "/usr/bin")
    assert not awscli.user_bin_on_path()


@pytest.mark.parametrize(
    ("machine", "arch"),
    [("x86_64", "x86_64"), ("AMD64", "x86_64"), ("aarch64", "aarch64"), ("arm64", "aarch64")],
)
def test_linux_install_plan_is_per_user_without_sudo(
    home: Path, tmp_path: Path, machine: str, arch: str
) -> None:
    plan = awscli.linux_install_plan(tmp_path / "work", machine)
    assert plan is not None
    assert plan.url == f"https://awscli.amazonaws.com/awscli-exe-linux-{arch}.zip"
    assert plan.install_args == [
        str(tmp_path / "work" / "aws" / "install"),
        "-i",
        str(home / ".local" / "aws-cli"),
        "-b",
        str(home / ".local" / "bin"),
        "--update",
    ]
    steps = plan.describe()
    assert steps[0].startswith(f"curl -fsSL {plan.url}")
    assert not any("sudo" in step for step in steps)


def test_linux_install_plan_unknown_arch(tmp_path: Path) -> None:
    assert awscli.linux_install_plan(tmp_path, "riscv64") is None


def _fake_cli_zip(dest: Path) -> None:
    with zipfile.ZipFile(dest, "w") as zf:
        info = zipfile.ZipInfo("aws/install")
        info.external_attr = (stat.S_IFREG | 0o755) << 16
        zf.writestr(info, "#!/bin/sh\n")
        zf.writestr("aws/dist/README", "x")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_install_linux_unpacks_with_exec_bits_and_runs_installer(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = awscli.linux_install_plan(tmp_path / "work", "x86_64")
    assert plan is not None
    fetched: list[str] = []
    ran: list[list[str]] = []

    def fetch(url: str, dest: Path) -> None:
        fetched.append(url)
        _fake_cli_zip(dest)

    def run(args: list[str]) -> int:
        ran.append(args)
        assert os.access(args[0], os.X_OK), "installer must keep its executable bit"
        _exe(plan.bin_dir / "aws")
        return 0

    monkeypatch.setattr(awscli, "read_version", lambda _p: (2, 33, 0))
    cli = awscli.install_linux(plan, fetch=fetch, run=run)
    assert fetched == [plan.url]
    assert ran == [plan.install_args]
    assert cli is not None and cli.supports_login
    assert cli.path == str(home / ".local" / "bin" / "aws")


def test_install_linux_reports_installer_failure(home: Path, tmp_path: Path) -> None:
    plan = awscli.linux_install_plan(tmp_path / "work", "x86_64")
    assert plan is not None
    cli = awscli.install_linux(plan, fetch=lambda _u, d: _fake_cli_zip(d), run=lambda _a: 1)
    assert cli is None


def test_extract_zip_rejects_path_traversal(tmp_path: Path) -> None:
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../escape.txt", "x")
    with pytest.raises(ValueError):
        awscli.extract_zip(archive, tmp_path / "out")
    assert not (tmp_path / "escape.txt").exists()


def test_download_only_from_aws(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        awscli.download("https://example.com/awscli.zip", tmp_path / "x.zip")


def test_macos_suggestions() -> None:
    assert awscli.macos_suggestions(has_brew=True)[0].startswith("brew install awscli")
    assert "AWSCLIV2.pkg" in awscli.macos_suggestions(has_brew=False)[0]
