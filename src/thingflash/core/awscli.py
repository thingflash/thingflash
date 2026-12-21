"""Find the AWS CLI, read its version, and install/upgrade it per user (no sudo)."""

from __future__ import annotations

import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

MIN_LOGIN_VERSION = (2, 32, 0)
DOWNLOAD_URL = "https://awscli.amazonaws.com/awscli-exe-linux-{arch}.zip"
MACOS_PKG_URL = "https://awscli.amazonaws.com/AWSCLIV2.pkg"
_VERSION_RE = re.compile(r"aws-cli/(\d+)\.(\d+)\.(\d+)")
_VERSION_TIMEOUT_S = 15
_DOWNLOAD_TIMEOUT_S = 60
_CHUNK = 1024 * 1024
_ARCHES = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}


@dataclass(frozen=True)
class AwsCli:
    path: str
    version: tuple[int, int, int] | None
    on_path: bool

    @property
    def version_str(self) -> str:
        return ".".join(map(str, self.version)) if self.version else "unknown version"

    @property
    def supports_login(self) -> bool:
        return self.version is not None and self.version >= MIN_LOGIN_VERSION


@dataclass(frozen=True)
class InstallPlan:
    url: str
    workdir: Path
    install_dir: Path
    bin_dir: Path

    @property
    def zip_path(self) -> Path:
        return self.workdir / "awscliv2.zip"

    @property
    def installer(self) -> Path:
        return self.workdir / "aws" / "install"

    @property
    def install_args(self) -> list[str]:
        return [
            str(self.installer),
            "-i",
            str(self.install_dir),
            "-b",
            str(self.bin_dir),
            "--update",
        ]

    def describe(self) -> list[str]:
        """The exact steps `install_linux` runs, in shell terms."""
        return [
            f"curl -fsSL {self.url} -o {self.zip_path}",
            f"unzip -q {self.zip_path} -d {self.workdir}",
            " ".join(self.install_args),
        ]


def user_install_dir() -> Path:
    return Path.home() / ".local" / "aws-cli"


def user_bin_dir() -> Path:
    return Path.home() / ".local" / "bin"


def user_bin_on_path() -> bool:
    target = _resolved(user_bin_dir())
    return any(
        _resolved(Path(p)) == target for p in os.environ.get("PATH", "").split(os.pathsep) if p
    )


def parse_version(text: str | None) -> tuple[int, int, int] | None:
    match = _VERSION_RE.search(text or "")
    if not match:
        return None
    major, minor, patch = (int(g) for g in match.groups())
    return major, minor, patch


def read_version(path: str) -> tuple[int, int, int] | None:
    try:
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=_VERSION_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_version(proc.stdout or proc.stderr)


def find() -> AwsCli | None:
    """The best AWS CLI on this machine: on PATH, or in the per-user install dir.

    Prefers one that supports `aws login`; otherwise returns the first found.
    """
    found: list[AwsCli] = []
    seen: set[Path] = set()
    candidates = [(shutil.which("aws"), True), (str(user_bin_dir() / "aws"), False)]
    for path, on_path in candidates:
        if not path or not os.access(path, os.X_OK) or _resolved(Path(path)) in seen:
            continue
        seen.add(_resolved(Path(path)))
        cli = AwsCli(path=path, version=read_version(path), on_path=on_path or user_bin_on_path())
        if cli.supports_login:
            return cli
        found.append(cli)
    return found[0] if found else None


def linux_arch(machine: str | None = None) -> str | None:
    return _ARCHES.get((machine or platform.machine()).lower())


def linux_install_plan(workdir: Path, machine: str | None = None) -> InstallPlan | None:
    arch = linux_arch(machine)
    if arch is None:
        return None
    return InstallPlan(
        url=DOWNLOAD_URL.format(arch=arch),
        workdir=workdir,
        install_dir=user_install_dir(),
        bin_dir=user_bin_dir(),
    )


Downloader = Callable[[str, Path], None]
Runner = Callable[[list[str]], int]


def download(url: str, dest: Path) -> None:
    if not url.startswith("https://awscli.amazonaws.com/"):
        raise ValueError(f"refusing to download the AWS CLI from {url}")
    with (
        urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT_S) as resp,  # noqa: S310
        dest.open("wb") as out,
    ):
        while chunk := resp.read(_CHUNK):
            out.write(chunk)


def _run(args: list[str]) -> int:
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        sys.stderr.write((proc.stderr or proc.stdout)[-2000:])
    return proc.returncode


def install_linux(
    plan: InstallPlan, *, fetch: Downloader = download, run: Runner = _run
) -> AwsCli | None:
    """Download, unpack and install the AWS CLI v2 for the current user (no sudo)."""
    plan.workdir.mkdir(parents=True, exist_ok=True)
    fetch(plan.url, plan.zip_path)
    extract_zip(plan.zip_path, plan.workdir)
    plan.bin_dir.mkdir(parents=True, exist_ok=True)
    if run(plan.install_args) != 0:
        return None
    installed = plan.bin_dir / "aws"
    if not installed.exists():
        return None
    return AwsCli(str(installed), read_version(str(installed)), on_path=user_bin_on_path())


def extract_zip(archive: Path, dest: Path) -> None:
    """Like `unzip`: keeps the executable bits and symlinks that `zipfile` would drop."""
    root = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            target = (dest / info.filename).resolve()
            if root not in target.parents and target != root:
                raise ValueError(f"unsafe path in archive: {info.filename}")
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                target.parent.mkdir(parents=True, exist_ok=True)
                link = zf.read(info).decode("utf-8")
                resolved = (target.parent / link).resolve()
                if resolved != root and root not in resolved.parents:
                    raise ValueError(f"unsafe link in archive: {info.filename}")
                if target.is_symlink() or target.exists():
                    target.unlink()
                target.symlink_to(link)
                continue
            zf.extract(info, dest)
            if mode & 0o777 and not info.is_dir():
                target.chmod(mode & 0o777)


def macos_suggestions(has_brew: bool | None = None) -> list[str]:
    has_brew = shutil.which("brew") is not None if has_brew is None else has_brew
    options = []
    if has_brew:
        options.append("brew install awscli   # or: brew upgrade awscli")
    options.append(
        f'curl -fsSL "{MACOS_PKG_URL}" -o AWSCLIV2.pkg'
        " && sudo installer -pkg AWSCLIV2.pkg -target /"
    )
    return options


def platform_key() -> str:
    return "linux" if sys.platform.startswith("linux") else sys.platform


def _resolved(path: Path) -> Path:
    try:
        return path.expanduser().resolve()
    except OSError:
        return path
